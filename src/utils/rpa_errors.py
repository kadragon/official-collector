# Trace: #145, #146
"""Expected pywinauto lookup, window lifetime, and native UI failures."""

import _ctypes
import logging

logger = logging.getLogger(__name__)


class _UnavailableCOMError(Exception):
    """Stand-in type for platforms where the Windows COM exception is absent."""


COMError: type[Exception] = getattr(_ctypes, "COMError", _UnavailableCOMError)
_BASE_ERRORS = (AttributeError, RuntimeError, OSError, ValueError, IndexError, COMError)

try:
    from pywinauto.findbestmatch import MatchError
    from pywinauto.findwindows import ElementAmbiguousError, ElementNotFoundError
    from pywinauto.timings import TimeoutError as PyWinAutoTimeoutError
    from pywinauto.uia_defines import NoPatternInterfaceError
except ImportError as error:
    logger.debug("Windows UI error types unavailable: %s", error)
    RPA_ERRORS: tuple[type[Exception], ...] = _BASE_ERRORS
else:
    RPA_ERRORS = _BASE_ERRORS + (
        ElementNotFoundError,
        ElementAmbiguousError,
        MatchError,
        PyWinAutoTimeoutError,
        NoPatternInterfaceError,
    )
