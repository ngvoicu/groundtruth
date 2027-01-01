"""The UTC day the Node tests give the Python they start (test/google_fixture.ts): with this folder on PYTHONPATH,
`datetime.now()` reads GT_TEST_UTC_DAY. harness/spend_cap.py has no option for it, so that no caller can move the day its
tariff ends."""
import datetime
import os


class Pinned(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(os.environ["GT_TEST_UTC_DAY"]).replace(tzinfo=tz)


datetime.datetime = Pinned
