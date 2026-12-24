"""创建继承正常 Windows 权限的合成测试临时目录。"""
import os
import shutil
import tempfile
import uuid
from pathlib import Path


class TemporaryDirectory:
    def __init__(self, prefix='test-', dir=None):
        root=Path(os.environ.get('AUDIT_TEST_TMPDIR',tempfile.gettempdir()))
        root.mkdir(parents=True,exist_ok=True)
        self.name=str(root/(prefix+uuid.uuid4().hex))
        Path(self.name).mkdir()

    def cleanup(self):
        path=Path(self.name)
        if path.exists():
            shutil.rmtree(path)

    def __enter__(self):
        return self.name

    def __exit__(self, *_):
        self.cleanup()
