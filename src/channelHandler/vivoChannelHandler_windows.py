# coding=UTF-8
"""
 Copyright (c) 2024 KKeygen & other contributors.

 This program is free software: you can redistribute it and/or modify
 it under the terms of the GNU General Public License as published by
 the Free Software Foundation, either version 3 of the License, or
 (at your option) any later version.

 This program is distributed in the hope that it will be useful,
 but WITHOUT ANY WARRANTY; without even the implied warranty of
 MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 GNU General Public License for more details.

 You should have received a copy of the GNU General Public License
 along with this program. If not, see <https://www.gnu.org/licenses/>.
"""
import time
import channelmgr

from cloudRes import CloudRes
from envmgr import genv
from logutil import setup_logger, user_notice
from channelHandler.channelUtils import getShortGameId
from channelHandler.vivoLogin.vivoChannel import VivoLogin

from channelHandler.subaccounts import select_accounts
from channelHandler.vivoLogin.subaccounts import VivoAccountMixin


class vivoSubAccount:
    def __init__(self, data: dict) -> None:
        self.nickName = data.get("nickName", "默认帐号")
        self.subRole = data.get("subRole", "")
        self.subLevel = data.get("subLevel", "")
        self.createTime = data.get("createTime", 0)
        self.lastLoginAt = data.get("lastLoginAt", 0)
        self.lastLogin = data.get("lastLogin", False)
        self.openToken = data.get("openToken", "")
        self.subOpenId = data.get("subOpenId", "")

class vivoLoginResp:
    def __init__(self, data: dict) -> None:
        self.openId = data.get("openId", "")
        self.phone = data.get("phone", "")
        self.subMax = data.get("subMax", 4)
        self.subAccounts = [vivoSubAccount(x) for x in data.get("subAccounts", [])]
        self.nickName = data.get("nickName", "")

class vivoChannel(VivoAccountMixin, channelmgr.channel):

    def __init__(
        self,
        login_info: dict,
        user_info: dict = {},
        ext_info: dict = {},
        device_info: dict = {},
        create_time: int = int(time.time()),
        last_login_time: int = 0,
        name: str = "",
        game_id: str = "",
        chosenAccount: str = "",
        uuid: str = "",
        cookies: dict = {},
        cookieRecords=None,
    ) -> None:
        super().__init__(
            login_info,
            user_info,
            ext_info,
            device_info,
            create_time,
            last_login_time,
            name,
            uuid=uuid,
        )
        self.logger = setup_logger()
        self.crossGames = False
        cloudRes = CloudRes()

        self.game_id = game_id
        self.cookies = cookies
        if cookieRecords is not None and (not isinstance(cookieRecords, list)
                or any(not isinstance(item, dict) for item in cookieRecords)):
            raise ValueError("Invalid saved Vivo cookie records")
        self.cookieRecords = None if cookieRecords is None else [dict(item) for item in cookieRecords]
        real_game_id = getShortGameId(game_id)
        res = cloudRes.get_channelData(self.channel_name, real_game_id)
        if res == None:
            self.logger.error(f"Failed to get channel config for {self.name}")
            self.logger.warning(f"游戏{real_game_id}-渠道{self.channel_name}不支持小号登录，使用默认账号")
            user_notice(f"游戏{real_game_id}-渠道{self.channel_name}暂不支持小号登录，如有需要，请参照教程联系开发者。即将开始默认账号登录。")
            self.crossGames=True
            self.vivoLogin = VivoLogin()
        else:
            self.vivoLogin = VivoLogin(res.get(self.channel_name))

        self.vivoLogin.cookies = self.cookies
        self.vivoLogin.cookieRecords = self.cookieRecords

        self.chosenAccount = chosenAccount
        self.realGameId = real_game_id
        self.uniBody = None
        self.uniData = None
        self.session: vivoLoginResp = None
        self.activeAccount:vivoSubAccount = None


    def _refresh_open_token(self) -> bool:
        if self.activeAccount is None:
            return False
        self.activeAccount.openToken = ""
        open_token = self.vivoLogin.loginSubAccount(self.activeAccount.subOpenId)
        if not open_token:
            return False
        self.activeAccount.openToken = open_token
        self.cookies = self.vivoLogin.cookies
        self.cookieRecords = self.vivoLogin.cookieRecords
        return True


    def request_user_login(self, on_complete=None, user_id: str = "", game_id=""):
        genv.set("GLOB_LOGIN_UUID", self.uuid)
        def _accept(resp):
            result = self._apply_login_data(resp, user_id, game_id=game_id or self.game_id)
            if result is True:
                self.mark_manual_login_success(game_id or self.game_id)
            return result

        def _on_browser_done(resp):
            try:
                result = _accept(resp)
            except Exception as error:
                result = error
            on_complete(result)
        try:
            if on_complete is not None:
                self.vivoLogin.webLogin(self.cookies, on_complete=_on_browser_done,
                                        cookie_records=self.cookieRecords,
                                        on_browser_login=lambda: self.unisdk_cache.clear())
                return None
            return _accept(self.vivoLogin.webLogin(self.cookies,
                           cookie_records=self.cookieRecords,
                           on_browser_login=lambda: self.unisdk_cache.clear()))
        except Exception as error:
            if on_complete is not None:
                on_complete(error)
                return None
            raise

    def _apply_login_data(self, resp, user_id="", *, interactive=True, game_id=""):
        if isinstance(resp, Exception):
            raise resp
        if resp is None or resp is False:
            return resp
        if not isinstance(resp, dict) or not resp.get("openId"):
            return False
        candidate = vivoLoginResp(resp)
        if not candidate.subAccounts or any(not account.subOpenId for account in candidate.subAccounts):
            return False
        if self.chosenAccount and user_id and self.chosenAccount != user_id:
            return False
        chosen_id = self.chosenAccount or user_id
        selected = next((account for account in candidate.subAccounts if account.subOpenId == chosen_id), None)
        if chosen_id and selected is None:
            if interactive:
                import app_state
                app_state.toast("vivo 未返回此记录绑定的小号，请确认登录的渠道账号或重新导入。", duration=6000)
            return False
        if selected is None and len(candidate.subAccounts) == 1:
            selected = candidate.subAccounts[0]
        if selected is None:
            if not interactive:
                return False
            choice = select_accounts(self, "vivo", candidate.subAccounts,
                                     [str(account.nickName) for account in candidate.subAccounts])
            if not choice:
                return None
            selected = choice[0]
        token = self.vivoLogin.loginSubAccount(selected.subOpenId)
        if not token:
            return False
        selected.openToken = token
        if self.session is not None and getattr(self.session, 'openId', None) != candidate.openId:
            self.unisdk_cache.clear()
        self.session = candidate
        self.activeAccount = selected
        self.chosenAccount = selected.subOpenId
        self.observe_sdkuid(selected.subOpenId, game_id or self.game_id)
        self.cookies = self.vivoLogin.cookies
        self.cookieRecords = self.vivoLogin.cookieRecords
        if self.name == self.uuid:
            self.name = f"{candidate.nickName}-{selected.nickName}"
        return True

    def is_token_valid(self):
        return bool(
            self.session is not None
            and self.activeAccount is not None
            and self.activeAccount.openToken
        )

    @classmethod
    def from_dict(cls, data: dict):
        return cls(
            login_info=data.get("login_info", {}),
            user_info=data.get("user_info", {}),
            ext_info=data.get("ext_info", {}),
            device_info=data.get("device_info", {}),
            create_time=data.get("create_time", int(time.time())),
            last_login_time=data.get("last_login_time", 0),
            name=data.get("name", ""),
            game_id=data.get("game_id", ""),
            chosenAccount=data.get("chosenAccount", ""),
            uuid=data.get("uuid", ""),
            cookies=data.get("cookies", {}),
            cookieRecords=data.get("cookieRecords"),
        )

    def get_uniSdk_data(self, game_id: str = "", on_complete=None, *, interactive=True):
        genv.set("GLOB_LOGIN_UUID", self.uuid)
        if (game_id and not getattr(self, "crossGames", False)
                and getShortGameId(game_id) != getShortGameId(self.game_id)):
            return on_complete(False) if on_complete else False
        should_refresh_open_token = self.is_token_valid()
        if game_id == "":
            game_id = self.game_id
        self.logger.info(f"Get unisdk data for {self.name}")

        if not self.is_token_valid():
            if not interactive:
                restored = self._apply_login_data(self.vivoLogin.webLogin(
                    self.cookies, interactive=False, cookie_records=self.cookieRecords),
                    interactive=False, game_id=game_id)
                if restored is not True:
                    if on_complete is not None:
                        on_complete(False)
                    return False
            elif on_complete is not None:
                def _on_login_done(success):
                    try:
                        if success is True and self.is_token_valid():
                            result = self._build_unisdk_data(game_id)
                        else:
                            result = success
                    except Exception as error:
                        result = error
                    on_complete(result)
                self.request_user_login(on_complete=_on_login_done, game_id=game_id)
                return None
            else:
                success = self.request_user_login(game_id=game_id)
                if success is not True:
                    return success

        if should_refresh_open_token:
            if not self._refresh_open_token():
                if on_complete is not None:
                    on_complete(False)
                return False

        try:
            result = self._build_unisdk_data(game_id)
        except Exception as error:
            if on_complete is None:
                raise
            result = error
        if on_complete is not None:
            on_complete(result)
            return None
        return result
