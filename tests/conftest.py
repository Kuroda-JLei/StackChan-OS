import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from simulator import StackChanDevice  # noqa: E402


@pytest.fixture()
def device() -> StackChanDevice:
    """未联网的裸设备，用于纯固件逻辑用例。"""
    return StackChanDevice()


@pytest.fixture()
def ws_url() -> str:
    """真机联调时用 STACKCHAN_WS 覆盖，默认连本地模拟器。"""
    return os.environ.get("STACKCHAN_WS", "ws://127.0.0.1:8765")
