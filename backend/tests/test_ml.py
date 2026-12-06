"""ML engine: validation, leakage-safe features, splitting, metrics, real LightGBM
training through the worker, approval/publish/rollback, inference, recommendations."""

from __future__ import annotations

import random
from datetime import date

import numpy as np
import pandas as pd

from app.core.timeutils import add_months, today
from app.ml import data_validation, evaluation, training
from app.ml.feature_engineering import FEATURES, build_features
from app.ml.preprocessing import monthly_panel


# ------------------------------------------------------------------ unit tests (pure functions)
def _tx(months=14, cats=(1, 2, 3), seed=1):
    rng = random.Random(seed)
    t = today()
    rows = []
    for k in range(months, 0, -1):
        y, m = add_months(t.year, t.month, -k)
        for cid in cats:
            for _ in range(4):
                rows.append({"id": len(rows) + 1, "expense_date": date(y, m, rng.randint(1, 28)),
                             "amount": round(rng.uniform(200, 800) * cid + 50 * m, 2), "category_id": cid,
                             "category_name": f"Cat{cid}", "description": "x"})
    return pd.DataFrame(rows)


def test_validation_requires_minimum_history():
    rep, _ = data_validation.validate(_tx(months=3), today())
    assert not rep.sufficient and any("6 complete months" in r for r in rep.reasons)
    rep, clean = data_validation.validate(_tx(months=12), today())
    assert rep.sufficient and rep.complete_months == 12 and rep.categories == 3
    # The current (partial) month is never used for training.
    cur = pd.Timestamp(today().year, today().month, 1)
    assert (clean["month"] < cur).all()


def test_validation_reports_quality_issues():
    df = _tx(months=10)
    df.loc[0, "amount"] = -5
    df.loc[1, "amount"] = 10_000_000
    rep, _ = data_validation.validate(df, today())
    assert rep.invalid_amounts == 1 and rep.outliers >= 1


def test_features_have_no_target_leakage():
    _, clean = data_validation.validate(_tx(months=10), today())
    panel = monthly_panel(clean)
    feat = build_features(panel, sorted(panel["category_id"].unique()))
    for _cid, grp in feat.groupby("category_id"):
        grp = grp.sort_values("month").reset_index(drop=True)
        # lag1 of month i equals the actual of month i-1, never month i itself.
        assert np.allclose(grp["lag1"].iloc[1:].to_numpy(), grp["amount"].iloc[:-1].to_numpy())
        assert np.isnan(grp["lag1"].iloc[0])
    # Changing the target of the last month must not change any feature of that month.
    last = feat["month"].max()
    panel2 = panel.copy()
    panel2.loc[panel2["month"] == last, "amount"] *= 100
    feat2 = build_features(panel2, sorted(panel["category_id"].unique()))
    a = feat[feat["month"] == last][FEATURES[1:]].astype(float).to_numpy()
    b = feat2[feat2["month"] == last][FEATURES[1:]].astype(float).to_numpy()
    assert np.allclose(a, b, equal_nan=True)


def test_chronological_rolling_origin_split():
    _, clean = data_validation.validate(_tx(months=12), today())
    panel = monthly_panel(clean)
    feat = build_features(panel, sorted(panel["category_id"].unique()))
    folds = training.fold_months(feat)
    assert len(folds) == 3 and folds == sorted(folds)
    res = training.rolling_origin(feat, training.default_params(len(feat)))
    assert len(res.folds) == 3
    for f in res.folds:
        assert f["train_rows"] > 0 and f["validation_rows"] > 0
    assert set(res.rows.columns) >= {"actual", "model", "baseline"}


def test_metrics_and_mape_guard():
    m = evaluation.metrics([100, 200, 300, 400, 500], [110, 190, 310, 390, 520])
    assert m["mae"] == 12.0 and m["wape"] == 4.0 and m["r2"] is not None and m["mape"] is not None
    z = evaluation.metrics([0, 100, 200], [10, 90, 210])
    assert z["mape"] is None and "zero" in z["mape_note"]


def test_recommendation_logic():
    folds = [{"model_wape": 10, "baseline_wape": 20}] * 3
    rec, reasons = evaluation.recommend(data_sufficient=True, folds=folds, cat_model={"wape": 10},
                                        cat_baseline={"wape": 20}, total_model={"wape": 8},
                                        total_baseline={"wape": 12}, production=None, unreliable_share=0,
                                        validation_rows=30)
    assert rec == "RECOMMENDED" and reasons
    rec, _ = evaluation.recommend(data_sufficient=True, folds=folds, cat_model={"wape": 30}, cat_baseline={"wape": 20},
                                  total_model={"wape": 30}, total_baseline={"wape": 20}, production=None,
                                  unreliable_share=0, validation_rows=30)
    assert rec == "NOT_RECOMMENDED"
    rec, _ = evaluation.recommend(data_sufficient=True, folds=folds[:1], cat_model={"wape": 10},
                                  cat_baseline={"wape": 20}, total_model={}, total_baseline={}, production=None,
                                  unreliable_share=0, validation_rows=5)
    assert rec == "INSUFFICIENT_DATA"


# ------------------------------------------------------------------ integration (real LightGBM)
def _seed_history(client, months=14):
    async def go():
        from app.database.session import SessionLocal
        from app.models import Category, Expense, User

        rng = random.Random(7)
        t = today()
        from sqlalchemy import select

        async with SessionLocal() as db:
            admin = await db.scalar(select(User).where(User.user_id == "superadmin"))
            cats = list(await db.scalars(select(Category).where(Category.household_id == admin.household_id)
                                         .order_by(Category.id).limit(5)))
            for k in range(months, -1, -1):
                y, m = add_months(t.year, t.month, -k)
                last_day = t.day if k == 0 else 28
                for i, c in enumerate(cats):
                    base = 1500 * (i + 1) * (1.15 if m in (10, 11) else 1.0)
                    for _ in range(3):
                        db.add(Expense(household_id=admin.household_id, description=f"{c.name} purchase",
                                       amount=round(base / 3 * rng.uniform(0.8, 1.2), 2),
                                       expense_date=date(y, m, rng.randint(1, last_day)), category_id=c.id,
                                       payment_method="UPI", paid_by_id=admin.id, created_by_id=admin.id))
            await db.commit()
    client.call(go)


def _train(client, admin):
    from app.workers.runner import process_training_jobs

    r = admin.post("/api/v1/ml/training")
    assert r.status_code == 202, r.text
    client.call(process_training_jobs)
    job = admin.get(f"/api/v1/ml/training/{r.json()['id']}").json()
    assert job["status"] == "SUCCEEDED", job
    return job


def test_training_disabled_blocks_everyone(client):
    admin = client.super_admin()
    r = admin.post("/api/v1/ml/training")
    assert r.status_code == 403 and r.json()["error"]["code"] == "TRAINING_DISABLED"
    logs = admin.get("/api/v1/audit-logs", params={"action": "ml."}).json()["items"]
    assert any(entry["action"] == "ml.training_denied" for entry in logs)


def test_training_waits_for_enough_data_and_baseline_stays(client):
    admin = client.super_admin()
    admin.put("/api/v1/ml/settings", json={"training_enabled": True})
    _seed_history(client, months=2)
    ready = admin.get("/api/v1/ml/readiness").json()
    assert ready["ready"] is False and ready["complete_months"] == 2 and ready["needed_months"] == 6
    # Manual training is refused up front: no job, no model.
    r = admin.post("/api/v1/ml/training")
    assert r.status_code == 422 and r.json()["error"]["code"] == "NOT_ENOUGH_DATA"
    assert admin.get("/api/v1/ml/training").json() == []
    # Scheduled training does not start either.
    from app.workers.runner import schedule_training

    admin.put("/api/v1/ml/settings", json={"scheduled_training_enabled": True})
    assert client.call(schedule_training) == 0
    assert admin.get("/api/v1/ml/training").json() == []
    pred = admin.get("/api/v1/ml/predictions").json()
    assert pred["source"] == "baseline" and "Baseline" in pred["source_label"]


def test_full_lifecycle_train_publish_predict_rollback(client):
    admin = client.super_admin()
    admin.put("/api/v1/ml/settings", json={"training_enabled": True})
    _seed_history(client, months=14)

    job = _train(client, admin)
    m1 = admin.get(f"/api/v1/ml/models/{job['model_id']}").json()
    assert m1["status"] == "AWAITING_APPROVAL" and m1["algorithm"] == "LightGBM"
    metrics = m1["metrics"]
    for key in ("mae", "rmse", "wape"):
        assert metrics["category"][key] is not None and metrics["category_baseline"][key] is not None
        assert metrics["total"][key] is not None
    assert metrics["train_rows"] > 0 and metrics["validation_rows"] > 0 and metrics["feature_count"] == len(FEATURES)
    assert m1["recommendation"] in ("RECOMMENDED", "CONDITIONALLY_RECOMMENDED", "NOT_RECOMMENDED", "INSUFFICIENT_DATA")
    assert m1["checksum"] and m1["evaluations"]["folds"]["details"]
    assert m1["evaluations"]["feature_importance"]["details"]

    # Not published automatically: predictions still use the baseline.
    assert admin.get("/api/v1/ml/predictions").json()["source"] == "baseline"
    ack = m1["recommendation"] in ("NOT_RECOMMENDED", "INSUFFICIENT_DATA")
    r = admin.post(f"/api/v1/ml/models/{m1['id']}/publish", json={"note": "ok", "acknowledge_warnings": ack})
    assert r.status_code == 200, r.text
    pred = admin.get("/api/v1/ml/predictions").json()
    assert pred["source"] == "model" and pred["model_version"] == m1["version"]
    assert pred["summary"]["next_month_forecast"] is not None
    assert all(float(c["next_month_forecast"]) >= 0 for c in pred["categories"] if c["next_month_forecast"])

    # A second model, published, then rolled back to v1.
    job2 = _train(client, admin)
    m2 = admin.get(f"/api/v1/ml/models/{job2['model_id']}").json()
    assert m2["metrics"]["production"] is not None  # compared with the production model
    ack2 = m2["recommendation"] in ("NOT_RECOMMENDED", "INSUFFICIENT_DATA")
    assert admin.post(f"/api/v1/ml/models/{m2['id']}/publish",
                      json={"acknowledge_warnings": ack2}).status_code == 200
    models = {m["id"]: m["status"] for m in admin.get("/api/v1/ml/models").json()}
    assert models[m1["id"]] == "ARCHIVED" and models[m2["id"]] == "PUBLISHED"
    r = admin.post("/api/v1/ml/models/rollback", json={"note": "rollback test"})
    assert r.status_code == 200 and r.json()["id"] == m1["id"]
    assert admin.get("/api/v1/ml/predictions").json()["model_version"] == m1["version"]
    pubs = admin.get("/api/v1/ml/publications").json()
    assert [p["action"] for p in pubs][:1] == ["ROLLBACK"]

    # Recommendations are grounded in data and carry their source.
    recs = admin.post("/api/v1/ml/recommendations/refresh").json()
    assert recs and all(r["title"] and r["explanation"] and r["source"] and r["generated_at"] for r in recs)
    assert any(r["kind"] == "forecast" and "LightGBM" in r["source"] for r in recs)
    # Members can view predictions/recommendations but not ML admin.
    member = client.make_user(admin, "viewer")
    assert member.get("/api/v1/ml/predictions").status_code == 200
    assert member.get("/api/v1/ml/recommendations").status_code == 200
    assert member.get("/api/v1/ml/models").status_code == 403


def test_reject_model(client):
    admin = client.super_admin()
    admin.put("/api/v1/ml/settings", json={"training_enabled": True})
    _seed_history(client, months=10)
    job = _train(client, admin)
    r = admin.post(f"/api/v1/ml/models/{job['model_id']}/reject", json={"note": "not good enough"})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert admin.post(f"/api/v1/ml/models/{job['model_id']}/publish", json={}).status_code == 409


def test_loss_metrics_have_95pct_bootstrap_ci():
    rng = np.random.default_rng(0)
    y = rng.uniform(100, 1000, 60)
    p = y + rng.normal(0, 50, 60)
    m = evaluation.metrics(y, p)
    ci = m["ci95"]
    assert ci["available"] and ci["level"] == 0.95
    for k in ("mae", "rmse", "wape"):
        lo, hi = ci[k]
        assert lo <= m[k] <= hi and lo < hi
    assert evaluation.metrics([1, 2], [1, 2])["ci95"]["available"] is False


def test_conformal_quantile_finite_sample():
    errs = np.arange(1, 21) / 100  # 0.01 .. 0.20
    q = evaluation.conformal_quantile(errs)
    assert q == 0.20  # ceil(21*0.95)=20 -> 20th smallest
    assert evaluation.conformal_quantile([0.1, 0.3]) == 0.3  # tiny sample: conservative max
    assert evaluation.conformal_quantile([]) is None


def test_loss_curve_records_train_and_validation():
    _, clean = data_validation.validate(_tx(months=12), today())
    panel = monthly_panel(clean)
    feat = build_features(panel, sorted(panel["category_id"].unique()))
    curve = training.loss_curve(feat, training.default_params(len(feat)))
    assert curve and len(curve["train"]) == len(curve["validation"]) == len(curve["rounds"])
    assert "tweedie" in curve["metric"] and 1 <= curve["best_round"] <= curve["n_rounds"]


def test_admin_ignores_months_before_tracking_started(client):
    from datetime import timedelta

    from app.core.timeutils import add_months, today

    admin = client.super_admin()
    member = client.make_user(admin, "hsmember")
    t = today()
    cat = next(c["id"] for c in admin.get("/api/v1/categories").json() if c["name"] == "Groceries")
    oy, om = add_months(t.year, t.month, -3)
    old = admin.post("/api/v1/expenses", json={"description": "Old", "amount": "5000", "category_id": cat,
                                               "expense_date": f"{oy}-{om:02d}-10"})
    assert old.status_code == 201, old.text
    admin.post("/api/v1/expenses", json={"description": "Now", "amount": "100", "category_id": cat,
                                         "expense_date": t.isoformat()})
    assert len(admin.get("/api/v1/analytics/dashboard").json()["monthly"]) == 12
    # Members cannot change it; a future month is refused.
    assert member.put("/api/v1/analytics/history-start", json={"history_start": t.isoformat()}).status_code == 403
    future = (t.replace(day=1) + timedelta(days=40)).isoformat()
    assert admin.put("/api/v1/analytics/history-start", json={"history_start": future}).status_code == 422
    r = admin.put("/api/v1/analytics/history-start", json={"history_start": t.isoformat()})
    assert r.status_code == 200 and r.json()["history_start"] == t.replace(day=1).isoformat()
    assert member.get("/api/v1/analytics/history-start").json()["history_start"] == t.replace(day=1).isoformat()
    d = admin.get("/api/v1/analytics/dashboard").json()
    assert len(d["monthly"]) == 1 and d["history_start"] == t.replace(day=1).isoformat()
    # The old expense is kept, but forecasts no longer see it.
    assert admin.get(f"/api/v1/expenses/{old.json()['id']}").status_code == 200
    assert admin.get("/api/v1/ml/readiness").json()["expenses"] == 0
    assert admin.put("/api/v1/analytics/history-start", json={"history_start": None}).json()["history_start"] is None


def test_admin_ignores_single_months(client):
    from app.core.timeutils import add_months, today

    admin = client.super_admin()
    member = client.make_user(admin, "ignmember")
    t = today()
    cat = next(c["id"] for c in admin.get("/api/v1/categories").json() if c["name"] == "Groceries")
    y, m = add_months(t.year, t.month, -2)
    ym = f"{y}-{m:02d}"
    admin.post("/api/v1/expenses", json={"description": "Wedding month", "amount": "90000", "category_id": cat,
                                         "expense_date": f"{ym}-15"})
    before = admin.get("/api/v1/ml/readiness").json()["expenses"]
    assert member.put("/api/v1/analytics/history-start", json={"ignored_months": [ym]}).status_code == 403
    assert admin.put("/api/v1/analytics/history-start", json={"ignored_months": ["2999-01"]}).status_code == 422
    assert admin.put("/api/v1/analytics/history-start", json={"ignored_months": ["2026-13"]}).status_code == 422
    r = admin.put("/api/v1/analytics/history-start", json={"ignored_months": [ym]})
    assert r.status_code == 200 and r.json()["ignored_months"] == [ym] and r.json()["history_start"] is None
    assert admin.get("/api/v1/ml/readiness").json()["expenses"] == before - 1
    d = admin.get("/api/v1/analytics/dashboard").json()
    assert ym in d["ignored_months"] and all((x["year"], x["month"]) != (y, m) for x in d["monthly"])
    # Leaving ignored_months out keeps the list; an empty list clears it.
    assert admin.put("/api/v1/analytics/history-start", json={"history_start": None}).json()["ignored_months"] == [ym]
    assert admin.put("/api/v1/analytics/history-start", json={"ignored_months": []}).json()["ignored_months"] == []
