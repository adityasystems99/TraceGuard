"""Keep Windows (incl. Modern Standby laptops) awake while a long job runs.

Usage: python scripts/keep_awake.py [hours]. Closing the lid can still sleep the machine.
"""
import ctypes
import sys
import time

ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2

hours = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0
end = time.time() + hours * 3600
while time.time() < end:
    ctypes.windll.kernel32.SetThreadExecutionState(
        ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
    )
    time.sleep(30)
