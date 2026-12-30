import logging
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version('pyail')
except PackageNotFoundError:  # Running directly from an uninstalled checkout.
    __version__ = '0+unknown'

FORMAT = "%(levelname)s [%(filename)s:%(lineno)s - %(funcName)s() ] %(message)s"
formatter = logging.Formatter(FORMAT)
default_handler = logging.StreamHandler()
default_handler.setFormatter(formatter)

logger = logging.getLogger(__name__)
logger.addHandler(default_handler)
logger.setLevel(logging.WARNING)


from .exceptions import (
    AILAuthenticationError, AILBadRequestError, AILConnectionError, AILInvalidURL, AILNotFoundError,
    AILPermissionError, AILRateLimitError, AILServerError, AILSSLError,
    AILTimeoutError, MissingDependency, NoKey, NoURL, PyAILEmptyResponse,
    PyAILError, PyAILInvalidFormat, PyAILNotImplementedYet, PyAILUnexpectedResponse,
)
from .api import PyAIL
