# -*- coding: utf-8 -*-


class PyAILError(Exception):
    """Base error for PyAIL. HTTP responses include their status code."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class MissingDependency(PyAILError):
    pass


class NoURL(PyAILError):
    pass


class NoKey(PyAILError):
    pass


class AILInvalidURL(PyAILError):
    pass


class AILConnectionError(PyAILError):
    pass


class AILTimeoutError(AILConnectionError):
    pass


class AILSSLError(AILConnectionError):
    pass


class PyAILInvalidFormat(PyAILError):
    pass


class AILServerError(PyAILError):
    @staticmethod
    def from_status(status_code):
        """Build a safe HTTP error without including server-provided text."""
        error, message = _HTTP_ERRORS.get(status_code, (AILServerError, 'AIL request failed'))
        return error(f'{message} (HTTP {status_code}).', status_code)


class AILBadRequestError(AILServerError):
    pass


class AILAuthenticationError(AILServerError):
    pass


class AILPermissionError(AILServerError):
    pass


class AILNotFoundError(AILServerError):
    pass


class AILRateLimitError(AILServerError):
    pass


_HTTP_ERRORS = {
    400: (AILBadRequestError, 'AIL rejected the request'),
    401: (AILAuthenticationError, 'AIL authentication failed'),
    403: (AILPermissionError, 'Access to the AIL resource was denied'),
    404: (AILNotFoundError, 'AIL resource not found'),
    429: (AILRateLimitError, 'AIL rate limit exceeded'),
}


class PyAILNotImplementedYet(PyAILError):
    pass


class PyAILUnexpectedResponse(PyAILError):
    pass


class PyAILEmptyResponse(PyAILError):
    pass
