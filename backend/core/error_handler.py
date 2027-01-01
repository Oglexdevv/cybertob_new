# 🧠 SAFE EXECUTION WRAPPER
#
# Before: if the AI engine crashed, the raw exception message (str(e))
# was sent straight back to the user in the chat response. That can leak
# internal details — file paths, library names, sometimes even fragments
# of data — which is useful information for an attacker probing the
# system. It also just looks unprofessional.
#
# Now: only the exception type is logged server-side (never a traceback,
# request body or chat text), and the user sees a generic safe message.

from backend.core.logger import log


def safe_run(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Exception as e:
        log(f"Internal error in {func.__name__}: {type(e).__name__}", level="error")
        return None  # Brain treats None as "fall through to next step"
