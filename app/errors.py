"""Domain errors mapped to a stable HTTP contract by one exception handler."""

from __future__ import annotations

from typing import Any


class SopError(Exception):
    status_code: int = 400
    code: str = "sop_error"

    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context = context


class TemplateNotFound(SopError):
    status_code = 404
    code = "sop_template_not_found"


class TemplateVersionNotFound(SopError):
    status_code = 404
    code = "sop_template_version_not_found"


class NoPublishedVersion(SopError):
    status_code = 409
    code = "no_published_version"


class TemplateNotApplicable(SopError):
    status_code = 422
    code = "template_not_applicable"


class TemplateGraphInvalid(SopError):
    status_code = 422
    code = "template_graph_invalid"


class BizObjectNotFound(SopError):
    status_code = 404
    code = "biz_object_not_found"


class BizObjectAccessDenied(SopError):
    status_code = 403
    code = "biz_object_access_denied"


class IdentitySecretMissing(SopError):
    """The service cannot verify any assertion: fail closed, never fall back to the header."""

    status_code = 503
    code = "identity_secret_missing"


class IdentityAssertionMissing(SopError):
    status_code = 401
    code = "identity_assertion_missing"


class IdentitySignatureInvalid(SopError):
    status_code = 401
    code = "identity_signature_invalid"


class IdentityTimestampExpired(SopError):
    status_code = 401
    code = "identity_timestamp_expired"


class IdentityNonceReplayed(SopError):
    status_code = 401
    code = "identity_nonce_replayed"


class EmployeeUnknown(SopError):
    status_code = 401
    code = "employee_unknown"


class SiteMismatch(SopError):
    status_code = 422
    code = "site_mismatch"


class RunNotFound(SopError):
    status_code = 404
    code = "sop_run_not_found"


class RunNotRunning(SopError):
    status_code = 409
    code = "sop_run_not_running"


class RunStepNotFound(SopError):
    status_code = 404
    code = "sop_run_step_not_found"


class CrmUnavailable(SopError):
    status_code = 503
    code = "crm_unavailable"
