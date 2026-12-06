// Entry point: send signed-in users to their home page, everyone else to sign in.
import { api } from "../api.js";

api.get("/auth/me")
  .then((me) => location.replace(me.status === "PENDING" ? "/pending.html"
    : me.must_change_password ? "/profile.html?force=1" : "/dashboard.html"))
  .catch(() => location.replace("/login.html"));
