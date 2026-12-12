"""Offline vivo import regressions with synthetic channel responses and a temporary store."""
import base64
import copy
import importlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import test_game_credential_lifecycle as lifecycle


class VivoSubaccountTests(unittest.TestCase):
    def setUp(self):
        fixture = lifecycle.CredentialLifecycleTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.manager = fixture.manager
        self.manager._pending_login_channel = None
        self.manager.save_records = types.MethodType(fixture.Manager.save_records, self.manager)
        self.Manager = fixture.Manager
        fixture.app.channels_helper = self.manager
        fixture.app.fake_device = {"udid": "fixture-device"}
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "channels.json"
        config = {"FP_CHANNEL_RECORD": str(self.path)}
        env = types.SimpleNamespace(get=config.get, set=config.__setitem__, discard_cached=Mock())
        fixture.namespace["genv"] = env
        lifecycle.source_classes("channelmgr.py", ("_load_channel_records", "legacy_record_source"), fixture.namespace)
        fixture.namespace["_manual_adapter"] = lambda name: (self.Adapter, "")
        utils = sys.modules["channelHandler.channelUtils"]
        utils.buildSAUTH = lambda channel, app, uid, token, game, *args: dict(
            gameid=game, login_channel=channel, sdkuid=uid, sessionid=token)
        utils.postSignedData = Mock(return_value={
            "unisdk_login_json": base64.b64encode(b'{"username":"fixture"}').decode()})
        self.response = dict(openId="parent", nickName="家长号", subAccounts=[
            dict(subOpenId="fixture-A", nickName="A"), dict(subOpenId="fixture-B", nickName="B")])
        self.fail = None
        self.calls = []
        case = self

        class Login:
            def __init__(self, package):
                self.cookies = {}
                self.cookieRecords = None

            def webLogin(self, cookies, on_complete=None, **kwargs):
                self.cookies = dict(cookies or {"test": "browser"})
                if not cookies:
                    self.cookieRecords = [{"value": "browser"}]
                if on_complete:
                    return on_complete(copy.deepcopy(case.response))
                return copy.deepcopy(case.response)

            def loginSubAccount(self, child):
                case.calls.append((child, self.cookies["test"]))
                self.cookies["test"] = child
                if self.cookieRecords:
                    self.cookieRecords[0]["value"] = child
                return "fixture-token-" + child if child != case.fail else None

        stack = patch.object(sys, "path", [str(lifecycle.SRC)] + sys.path)
        stack.start()
        self.addCleanup(stack.stop)
        sys.modules.update({
            "envmgr": types.SimpleNamespace(genv=env),
            "channelmgr": types.SimpleNamespace(channel=fixture.Base),
            "logutil": types.SimpleNamespace(setup_logger=Mock(), user_notice=Mock()),
            "cloudRes": types.SimpleNamespace(CloudRes=Mock()),
            "channelHandler.vivoLogin.vivoChannel": types.SimpleNamespace(VivoLogin=Login),
        })
        for name in ("vivoLogin.subaccounts", "vivoChannelHandler_windows", "vivoChannelHandler_legacy"):
            sys.modules.pop("channelHandler." + name, None)
        self.Adapter = importlib.import_module("channelHandler.vivoChannelHandler_windows").vivoChannel
        selector = patch("channelHandler.vivoLogin.subaccounts.select_accounts",
                         side_effect=lambda owner, provider, choices, labels, **kwargs: choices)
        self.select = selector.start()
        self.addCleanup(selector.stop)

    def save(self, game="h55"):
        self.assertIs(self.manager.manual_import("nearme_vivo", game), True)
        return self.manager.channels

    def test_both_platforms_restore_and_refresh_the_chosen_child(self):
        for platform in ("windows", "legacy"):
            with self.subTest(platform=platform):
                self.Adapter = importlib.import_module("channelHandler.vivoChannelHandler_" + platform).vivoChannel
                self.manager.channels.clear()
                self.calls.clear()
                a, b = self.save()
                self.assertEqual(self.calls, [("fixture-A", "browser"), ("fixture-B", "browser")])
                self.assertNotEqual(a.uuid, b.uuid)
                self.assertIsNot(a.vivoLogin, b.vivoLogin)
                self.assertIsNot(a.cookies, b.cookies)
                if platform == "windows":
                    self.assertEqual([r.cookieRecords[0]["value"] for r in (a, b)], ["fixture-A", "fixture-B"])
                restored = self.Manager()
                self.assertEqual(restored.list_channels("g37"), [])
                self.assertEqual({row["name"] for row in restored.list_channels("h55")}, {"家长号-A", "家长号-B"})
                for original in (b, a):
                    row = restored.query_channel(original.uuid)
                    child = original.chosenAccount
                    self.assertEqual(row.sdk_identity("h55"), ("h55", "nearme_vivo", child))
                    for interactive in (False, True):
                        packet = row.request_unisdk("h55", interactive=interactive, force=True)
                        self.assertEqual(packet["user_id"], child)
                        self.assertEqual(base64.b64decode(packet["token"]).decode(), "fixture-token-" + child)

    def test_reimport_one_keeps_custom_name_and_sibling(self):
        a, b = self.save()
        a.name = "我的 A"
        a.unisdk_cache.clear()
        self.select.side_effect = lambda owner, provider, choices, labels, **kwargs: choices[:1]
        self.save()
        self.assertEqual(len(self.manager.channels), 2)
        self.assertIs(self.manager.query_channel(b.uuid), b)
        updated = self.manager.query_channel(a.uuid)
        self.assertEqual(updated.name, "我的 A")
        self.assertIsNot(updated, a)
        self.assertEqual(updated.current_sdkuid(), "fixture-A")
        self.assertEqual(len(self.save("g37")), 3)

    def test_second_failure_and_cancel_do_not_change_previous_rows(self):
        old = self.save()[:]
        previous = self.path.read_bytes()
        self.fail = "fixture-B"
        self.assertIs(self.manager.manual_import("nearme_vivo", "h55"), False)
        self.select.side_effect = None
        self.select.return_value = None
        self.assertIsNone(self.manager.manual_import("nearme_vivo", "h55"))
        self.assertEqual(self.manager.channels, old)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_missing_bound_child_never_falls_back(self):
        a, _ = self.save()
        restored = self.Manager().query_channel(a.uuid)
        self.response["subAccounts"].pop(0)
        self.calls.clear()
        for interactive in (True, False):
            self.assertIs(restored.request_unisdk("h55", interactive=interactive, force=True), False)
        self.assertIs(restored.request_unisdk("g37", force=True), False)
        self.assertEqual(self.calls, [])
        self.assertEqual(restored.chosenAccount, "fixture-A")

    def test_duplicate_names_and_reordered_response(self):
        for account in self.response["subAccounts"]:
            account["nickName"] = "同名"
        a, b = self.save()
        self.assertNotEqual(a.name, b.name)
        self.assertNotIn("fixture-", a.name + b.name)
        self.response["subAccounts"].reverse()
        self.assertEqual(self.Manager().query_channel(a.uuid).request_unisdk("h55")["user_id"], "fixture-A")

    def test_ambiguous_identity_does_not_save(self):
        self.response["subAccounts"][1]["subOpenId"] = "fixture-A"
        self.assertIs(self.manager.manual_import("nearme_vivo", "h55"), False)
        self.select.assert_not_called()
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
