class MesserliWebError(RuntimeError):
    """Base error for the ZERF web adapter."""


class ConfigurationError(MesserliWebError):
    pass


class CertificateError(MesserliWebError):
    pass


class OriginPolicyError(MesserliWebError):
    pass


class AuthenticationError(MesserliWebError):
    pass


class SessionExpiredError(AuthenticationError):
    pass


class ApiContractError(MesserliWebError):
    pass


class RemoteBusinessError(MesserliWebError):
    pass


class AmbiguousWriteError(MesserliWebError):
    """The server may have accepted a write before the response was lost."""


class ProjectResolutionError(RemoteBusinessError):
    pass


class CostTypeResolutionError(RemoteBusinessError):
    pass

