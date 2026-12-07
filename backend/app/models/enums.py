from enum import StrEnum


class UserStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"
    DISABLED = "DISABLED"


class RoleCode(StrEnum):
    SUPER_ADMIN = "SUPER_ADMIN"
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"
    PENDING = "PENDING"
    REJECTED = "REJECTED"
    DISABLED = "DISABLED"


class Perm(StrEnum):
    USERS_MANAGE = "users.manage"
    EXPENSES_MANAGE = "expenses.manage"
    CATEGORIES_MANAGE = "categories.manage"
    BUDGETS_MANAGE = "budgets.manage"
    REPORTS_MANAGE = "reports.manage"
    ML_TRAIN = "ml.train"
    ML_PUBLISH = "ml.publish"
    SHEETS_MANAGE = "sheets.manage"
    SETTINGS_MANAGE = "settings.manage"
    AUDIT_VIEW = "audit.view"
    INVESTMENTS_MANAGE = "investments.manage"
    NOTICES_MANAGE = "notices.manage"


PERMISSION_DESCRIPTIONS = {
    Perm.USERS_MANAGE: "Approve, reject, create and manage user accounts in the household",
    Perm.EXPENSES_MANAGE: "Edit and delete any expense in the household",
    Perm.CATEGORIES_MANAGE: "Create, edit and deactivate categories",
    Perm.BUDGETS_MANAGE: "Create and edit budgets",
    Perm.REPORTS_MANAGE: "Export household-wide reports",
    Perm.ML_TRAIN: "Start LightGBM model training",
    Perm.ML_PUBLISH: "Approve, publish, reject and roll back ML models",
    Perm.SHEETS_MANAGE: "Configure and run Google Sheets synchronisation",
    Perm.SETTINGS_MANAGE: "Change application settings",
    Perm.AUDIT_VIEW: "View the audit log",
    Perm.INVESTMENTS_MANAGE: "Edit and delete any investment in the household",
    Perm.NOTICES_MANAGE: "Post, edit and remove notices for everyone in the household",
}

DEFAULT_ROLE_PERMISSIONS: dict[RoleCode, set[Perm]] = {
    RoleCode.SUPER_ADMIN: set(Perm),
    RoleCode.ADMIN: {Perm.USERS_MANAGE, Perm.EXPENSES_MANAGE, Perm.CATEGORIES_MANAGE,
                     Perm.BUDGETS_MANAGE, Perm.REPORTS_MANAGE, Perm.AUDIT_VIEW, Perm.INVESTMENTS_MANAGE,
                     Perm.NOTICES_MANAGE},
    RoleCode.MEMBER: set(),
    RoleCode.PENDING: set(),
    RoleCode.REJECTED: set(),
    RoleCode.DISABLED: set(),
}


class PaymentMethod(StrEnum):
    CASH = "CASH"
    UPI = "UPI"
    DEBIT_CARD = "DEBIT_CARD"
    CREDIT_CARD = "CREDIT_CARD"
    NET_BANKING = "NET_BANKING"
    BANK_TRANSFER = "BANK_TRANSFER"  # NEFT / RTGS / IMPS account-to-account transfer
    WALLET = "WALLET"
    CHEQUE = "CHEQUE"
    OTHER = "OTHER"


class Frequency(StrEnum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    QUARTERLY = "QUARTERLY"
    YEARLY = "YEARLY"


class JobStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class SyncOp(StrEnum):
    UPSERT = "UPSERT"
    DELETE = "DELETE"
    FULL_RESYNC = "FULL_RESYNC"


class ModelStatus(StrEnum):
    DRAFT = "DRAFT"
    TRAINING = "TRAINING"
    EVALUATED = "EVALUATED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    PUBLISHED = "PUBLISHED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    ARCHIVED = "ARCHIVED"


class ModelRecommendation(StrEnum):
    RECOMMENDED = "RECOMMENDED"
    CONDITIONALLY_RECOMMENDED = "CONDITIONALLY_RECOMMENDED"
    NOT_RECOMMENDED = "NOT_RECOMMENDED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


DEFAULT_CATEGORIES = [
    ("Groceries", "🛒"), ("Vegetables and fruits", "🥦"), ("Electricity", "💡"), ("Water", "🚰"),
    ("Internet and broadband", "🌐"), ("Rent and EMI", "🏠"), ("Household maintenance", "🔧"),
    ("Healthcare", "💊"), ("Transportation", "🚌"), ("Fuel", "⛽"), ("Shopping", "🛍️"),
    ("Dining and restaurants", "🍽️"), ("Entertainment", "🎬"), ("Education", "📚"),
    ("Domestic help", "🧹"), ("Insurance", "🛡️"), ("Subscriptions", "📺"), ("Travel", "✈️"),
    ("Miscellaneous", "📦"),
]
