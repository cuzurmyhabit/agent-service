"""Runtime clock probe shim (comparison experiments).

`sitecustomize.py` placed on PYTHONPATH inside the test container shifts the wall clock seen by
Python by AGENT_SERVICE_CLOCK_OFFSET seconds: time.time/time_ns, localtime/gmtime/ctime with no
argument, date.today/datetime.today (CPython calls time.time for these) and datetime.now/utcnow
(via a datetime subclass). Monotonic clocks are untouched.

Limits (stated, not hidden): C extensions and subprocesses read the real clock; code that kept a
reference to the original class before site import is not shifted; replacing the datetime class can
change behaviour by itself — so every probe also runs once with offset 0 through the same shim, and
a difference from the plain control run makes the probe "unusable" rather than "clock dependent".
"""

OFFSETS = (0, -631_152_000, 347_155_200)   # same clock, ≈20 years earlier, ≈11 years later
MOUNT = "/opt/agent-service-clock"

SHIM = '''\
import datetime as _dt
import os as _os
import time as _t

_OFF = float(_os.environ.get("AGENT_SERVICE_CLOCK_OFFSET", "0") or 0)
_time, _time_ns = _t.time, _t.time_ns
_t.time = lambda: _time() + _OFF
_t.time_ns = lambda: _time_ns() + int(_OFF * 1_000_000_000)
_lt, _gm, _ct = _t.localtime, _t.gmtime, _t.ctime
_t.localtime = lambda secs=None: _lt(_t.time() if secs is None else secs)
_t.gmtime = lambda secs=None: _gm(_t.time() if secs is None else secs)
_t.ctime = lambda secs=None: _ct(_t.time() if secs is None else secs)


class datetime(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(_t.time(), tz)

    @classmethod
    def utcnow(cls):
        return cls.fromtimestamp(_t.time(), _dt.timezone.utc).replace(tzinfo=None)


_dt.datetime = datetime
'''
