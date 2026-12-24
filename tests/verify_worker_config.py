"""Offline regression: a temporary config read failure must not kill the worker."""
import os
import sys
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).parent.resolve()
TARGET = HERE.parent
sys.path.insert(0, str(TARGET))

from test_support import TemporaryDirectory

with TemporaryDirectory(prefix='worker-config-retry-') as tmp:
    os.environ.update(DEMO_DB=str(Path(tmp) / 'reviews.sqlite3'),
                      DEMO_ROOT=str(tmp), DEMO_BATCH_ROOT='',
                      DEMO_CONFIG=str(Path(tmp) / 'config.json'))
    from audit import audit_core
    from audit import store
    from audit import worker

    store.init()
    instance = worker.AuditWorker(lambda: {}, lambda: {})
    failed_once = threading.Event()
    allow_recovery = threading.Event()
    scanned = threading.Event()
    calls = {'count': 0}

    def load_config():
        calls['count'] += 1
        if calls['count'] == 1:
            failed_once.set()
            raise ValueError('synthetic malformed config')
        allow_recovery.wait(3)
        return {'scan_seconds': 0, 'quiet_seconds': 0, 'model': 'mock'}

    def scan(_config):
        scanned.set()
        instance.stop_event.set()

    with patch.object(audit_core, 'load_config', side_effect=load_config), \
         patch.object(worker.recovery, 'lane', return_value=nullcontext(True)), \
         patch.object(instance, 'scan', side_effect=scan), \
         patch.object(instance, 'process_next', return_value=False):
        instance.start()
        assert failed_once.wait(2), 'worker never attempted the broken config'
        time.sleep(0.05)
        assert instance.is_alive(), 'worker exited after the first config error'
        assert not scanned.is_set(), 'worker scanned using a broken config'
        allow_recovery.set()
        assert scanned.wait(2), 'worker did not resume after config recovery'
        instance.join(2)
        assert not instance.is_alive(), 'worker did not stop after the synthetic recovery check'
        assert calls['count'] >= 2
        assert not instance.last_error

    print('Config read fails once, worker stays alive, resumes after repair, and exits cleanly: PASS')
