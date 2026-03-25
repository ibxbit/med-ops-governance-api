import enum


class RoleEnum(str, enum.Enum):
    ADMINISTRATOR = "administrator"
    REVIEWER = "reviewer"
    GENERAL_USER = "general_user"
    AUDITOR = "auditor"


class AccountStatusEnum(str, enum.Enum):
    ACTIVE = "active"
    LOCKED = "locked"
    DISABLED = "disabled"


class TokenTypeEnum(str, enum.Enum):
    ACCESS = "access"
    REFRESH = "refresh"
    PASSWORD_RESET = "password_reset"


class MembershipStatusEnum(str, enum.Enum):
    ACTIVE = "active"
    INVITED = "invited"
    SUSPENDED = "suspended"


class ProcessTypeEnum(str, enum.Enum):
    RESOURCE_APPLICATION = "resource_application"
    CREDIT_CHANGE = "credit_change"


class ProcessInstanceStatusEnum(str, enum.Enum):
    RUNNING = "running"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


class NodeTypeEnum(str, enum.Enum):
    START = "start"
    APPROVAL = "approval"
    PARALLEL = "parallel"
    ALLOCATION = "allocation"
    END = "end"


class TaskStatusEnum(str, enum.Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class SignPolicyEnum(str, enum.Enum):
    ANY_ONE = "any_one"
    ALL_REQUIRED = "all_required"


class ExportJobStatusEnum(str, enum.Enum):
    CREATED = "created"
    VALIDATING = "validating"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class BatchStatusEnum(str, enum.Enum):
    UPLOADED = "uploaded"
    VALIDATING = "validating"
    VALIDATED = "validated"
    IMPORTED = "imported"
    FAILED = "failed"


class BatchDetailStatusEnum(str, enum.Enum):
    PENDING = "pending"
    VALID = "valid"
    INVALID = "invalid"
    IMPORTED = "imported"


class QualityIssueTypeEnum(str, enum.Enum):
    MISSING = "missing"
    DUPLICATE = "duplicate"
    OUT_OF_BOUNDS = "out_of_bounds"
