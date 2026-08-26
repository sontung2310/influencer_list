import pytest

from x_influencer_discovery.worker_lock import (
    ExclusiveLocalXWorkerLock,
    XWorkerLockUnavailableError,
)


def test_local_x_worker_lock_rejects_a_competing_worker_and_releases_cleanly(tmp_path):
    path = tmp_path / "x-worker.lock"
    first = ExclusiveLocalXWorkerLock(path)
    second = ExclusiveLocalXWorkerLock(path)

    with first:
        with pytest.raises(XWorkerLockUnavailableError, match="another local X discovery worker"):
            second.acquire()

    with second:
        pass
