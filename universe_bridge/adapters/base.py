"""Adapter interface (SPEC 網頁轉接層). One implementation per website
(gemini_web, agy) plus a mock for W1 tests."""


class AdapterError(Exception):
    """Adapter-level failure -> engine tries the next adapter in adapter_order."""
    pass


class ChallengeDetected(Exception):
    """CAPTCHA / bot check / sign-in wall -> pause the bridge, notify Jimmy."""
    pass


class TimeoutDetected(Exception):
    """Web reply did not finish within the given deadline."""
    pass


class BaseAdapter:
    name = "base"

    def __init__(self, cfg=None):
        self.cfg = cfg or {}
        self.model_label = None
        self.logged_in = True

    # --- lifecycle -----------------------------------------------------
    def open_new_chat(self):
        raise NotImplementedError

    def select_model(self, prefs):
        """Pick the first model in prefs that exists; set self.model_label.
        Raise AdapterError if none found (engine then pauses/notifies per SPEC)."""
        raise NotImplementedError

    def attach_file(self, path):
        raise NotImplementedError

    def send(self, text):
        raise NotImplementedError

    def wait_done(self, timeout):
        raise NotImplementedError

    def read_last_reply(self):
        raise NotImplementedError

    def detect_signin(self):
        return False

    def detect_challenge(self):
        return False

    def close(self):
        pass
