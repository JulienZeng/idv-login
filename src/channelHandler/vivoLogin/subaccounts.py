# Copyright (c) 2024 KKeygen & other contributors. SPDX-License-Identifier: GPL-3.0-or-later
"""Import vivo subaccounts without sharing live sessions or saved credentials."""
import base64
import copy
import json
from uuid import uuid4

import app_state
from channelHandler.channelUtils import getShortGameId
from channelHandler.subaccounts import run_worker, select_accounts
from envmgr import genv


def account_labels(accounts):
    names = [str(a.get("nickName") or "").strip() or f"默认账号 {i}"
             for i, a in enumerate(accounts, 1)]
    return [f"{name}（{i}）" if names.count(name) > 1 else name
            for i, name in enumerate(names, 1)]


class VivoAccountMixin:
    def request_import_login(self, on_complete=None):
        """The browser supplies the parent once. Only manual import may add rows."""
        genv.set("GLOB_LOGIN_UUID", self.uuid)

        def choose(response):
            if response is None or response is False or isinstance(response, Exception):
                return response
            if not isinstance(response, dict) or not response.get("openId"):
                return False
            accounts = response.get("subAccounts")
            if not isinstance(accounts, list) or not accounts:
                return False
            ids = [a.get("subOpenId") for a in accounts if isinstance(a, dict)]
            if (len(ids) != len(accounts) or any(not isinstance(i, str) or not i.strip() for i in ids)
                    or len(set(ids)) != len(ids)):
                return False
            labels = account_labels(accounts)
            choices = list(zip(ids, labels))
            if not self.crossGames or len(choices) > 1:
                choices = select_accounts(self, "vivo", choices, labels, multiple=True)
            return choices or None

        def browser_done(response):
            try:
                choices = choose(response)
                if isinstance(choices, list):
                    if on_complete is None:
                        return self._prepare_vivo_records(response, choices)
                    run_worker(lambda: self._prepare_vivo_records(response, choices), on_complete)
                    return None
            except Exception as error:
                if on_complete is None:
                    raise
                choices = error
            return on_complete(choices) if on_complete else choices

        if on_complete is None:
            return browser_done(self.vivoLogin.webLogin(self.cookies))
        self.vivoLogin.webLogin(self.cookies, on_complete=browser_done)

    def _prepare_vivo_records(self, response, choices):
        # Snapshot the browser cookies before union/use can update the first row.
        seed = dict(game_id=self.game_id, user_info={}, ext_info={}, device_info={},
                    cookies=copy.deepcopy(self.vivoLogin.cookies))
        if hasattr(self, "cookieRecords"):
            seed["cookieRecords"] = copy.deepcopy(self.vivoLogin.cookieRecords)
        records = []
        parent = str(response.get("nickName") or "").strip()
        for sub_id, label in choices:
            if not records:
                record = self
            else:
                info = dict(self.login_info, code=uuid4().hex)
                record = type(self).from_dict(dict(copy.deepcopy(seed), login_info=info,
                                                   uuid="idv-nearme_vivo-" + info["code"]))
            if len(response["subAccounts"]) > 1:
                record.crossGames = False
            record.name = f"{parent}-{label}" if parent else label
            genv.set("GLOB_LOGIN_UUID", record.uuid)
            if record._apply_login_data(response, sub_id, interactive=False, game_id=self.game_id) is not True:
                return False
            # union/use just issued this child's token. A normal subsequent login
            # must refresh it, but requesting another token here would discard it.
            record.cache_unisdk(record._build_unisdk_data(self.game_id))
            records.append(record)
        return records

    def _build_extra_unisdk_data(self) -> str:
        fd = app_state.fake_device
        res = {
            "SAUTH_STR": "",
            "SAUTH_JSON": "",
        }
        extra_data = {
            "realname": json.dumps({"realname_type": 0, "age": 22}),
        }
        res.update(extra_data)
        json_data = {
            "extra_data": extra_data.get("extra_data"),
            "get_access_token": "1",
            "sdk_udid": fd["udid"],
            "realname": extra_data.get("realname"),
        }
        json_data.update(self.uniBody)

        str_data = json_data.copy()
        str_data.update({"username": self.uniSDKJSON["username"]})
        str_data = "&".join([f"{k}={v}" for k, v in str_data.items()])

        res["SAUTH_STR"] = base64.b64encode(str_data.encode()).decode()
        res["SAUTH_JSON"] = base64.b64encode(json.dumps(json_data).encode()).decode()
        return json.dumps(res)

    def _build_unisdk_data(self, game_id):
        import channelHandler.channelUtils as channelUtils

        self.uniBody = channelUtils.buildSAUTH(
            self.channel_name,
            self.channel_name,
            self.activeAccount.subOpenId,
            self.activeAccount.openToken,
            getShortGameId(game_id),
            "4.7.2.0",
            {
                "realname": json.dumps({"realname_type": 0, "age": 22}),
            },
        )
        fd = app_state.fake_device
        self.uniData = channelUtils.postSignedData(self.uniBody, getShortGameId(game_id), True)
        self.uniSDKJSON = json.loads(
            base64.b64decode(self.uniData["unisdk_login_json"]).decode()
        )
        res = {
            "user_id": self.activeAccount.subOpenId,
            "token": base64.b64encode(self.activeAccount.openToken.encode()).decode(),
            "login_channel": self.channel_name,
            "udid": fd["udid"],
            "app_channel": self.channel_name,
            "sdk_version": "4.7.2.0",
            "jf_game_id": getShortGameId(game_id),
            "pay_channel": self.channel_name,
            "extra_data": "",
            "extra_unisdk_data": self._build_extra_unisdk_data(),
            "gv": "157",
            "gvn": "1.5.80",
            "cv": "a1.5.0",
        }
        return res
