"""
Created on Tue Nov 12 16:39:47 2019

@author: wierinve
"""

import json
import logging
from collections.abc import Hashable
from typing import TypedDict, cast, get_type_hints

from flask import session
from flask_login import UserMixin, current_user
from idms.common.irods.config import iRODSConfig  # IRODSConfig
from idms.common.irods.sessions import UserManager  # irods_manager
from idms.common.irods.user import User as CommonUser
from idms.common.irods.user import UserAuthFailure, UserUnsupportedScheme
from irods.column import Criterion
from irods.models import Group, User, UserMeta

from idms.web.app.features import FEATURES
from idms.web.app.utils.appconfig import WebEnv, get_flask_config
from idms.web.app.utils.encryption import decrypt, encrypt

from . import cached_iqry, flaskcache

ATTR_DISPLAYNAME = 'sys::ad::displayName'

logger = logging.getLogger(__name__)

class AuthException(Exception):
    pass

class IRSettings:
    def __init__(self, user, prefix=''):
        self.user = user
        self.prefix = prefix

    def __getitem__(self, key):
        val = cached_iqry.qcollmetaval(f'/{current_user.irods_zone}/home/{current_user.username}', f'{self.prefix}{key}')
        if val is None:
            raise KeyError
        return json.loads(val)

    def __setitem__(self, key, value):
        cached_iqry.scollmetaval(f'/{current_user.irods_zone}/home/{current_user.username}', f'{self.prefix}{key}', json.dumps(value))

    def get(self, key, default=None):
        try:
            value = self[key]
        except KeyError:
            value = default
        return value
    
    def delete(self, key):
        attr = f'{self.prefix}{key}'
        cached_iqry.rmallcollmetaattr(f'/{current_user.irods_zone}/home/{current_user.username}', attr)

    def items(self):
        meta = cached_iqry.qcollmetadict(f'/{current_user.irods_zone}/home/{current_user.username}')
        keys = [ k[len(self.prefix):] for k in meta if k.startswith(self.prefix) ]
        return [ (k, self[k]) for k in keys ]

    def setdefault(self, key, default):
        try:
            value = self[key]
        except KeyError:
            self[key] = default
        return self[key]

class WebUserStoreDict(TypedDict):
    username: str
    env_tag: str
    encrypted_secret: str
    # is_admin: bool
    # fullname: str

class WebUser(CommonUser):
    # 2 lines for flask
    is_active = True
    is_anonymous = False

    _encrypt = staticmethod(encrypt)
    _decrypt = staticmethod(decrypt)

    web_env: WebEnv

    def __init__(self, irods_config: iRODSConfig, username: str, encrypted_secret: str, web_env: WebEnv, env_tag: str,
                 is_admin = None, is_authenticated: bool | None = None, fullname = None):
        super().__init__(irods_config, username, encrypted_secret)
        self.settings = IRSettings(self.username, prefix='ngsweb::')
        self.web_env = web_env
        self._is_admin = is_admin
        self._is_authenticated = True   # super().__init__ already ran check_auth()
        self._fullname = fullname
        self.env_tag = env_tag

    def __repr__(self):
        return f'WebUser({self.username})'
        
    def env_key(self) -> Hashable:
        raise DeprecationWarning

    @property
    def irods_server(self):
        return self.irods_config.host

    @property
    def irods_zone(self):
        return self.irods_config.zone

    @property
    def refdata_coll(self):
        return self.web_env.get('refdata_collection', None)

    @flaskcache.cache.memoize(timeout=5, make_name=flaskcache.dep_userzone)
    def feature(self, name):
        default = FEATURES.get(name, (None, 'false'))[1]
        return self.settings.get(f'feature::{name}', default) == 'true'

    @property
    def minilims_db(self):
        raise DeprecationWarning
        self.minilims_db = self.irods_env.get('minilims_db', 'sqlite://')

# Authentication properties

    @property
    def is_authenticated(self) -> bool:
        if self._is_authenticated is None:
            try:
                self.check_auth()
                self._is_authenticated = True
            except UserAuthFailure:
                self._is_authenticated = False
        return self._is_authenticated


    @property
    def password(self):
        raise DeprecationWarning("never fetch raw password")
        # return decrypt(self._encrypted_password)

    @property
    def native_password(self):
        if self.authentication_scheme not in ("pam_password", "native"):
            raise UserUnsupportedScheme(self.authentication_scheme)
        return self._decrypt(self._encrypted_secret)
        raise DeprecationWarning

    @property
    def is_admin(self):
        if self._is_admin is None:
            self._is_admin = False
            if self.is_authenticated:
                try:
                    session = UserManager().user(self).session()
                    user = session.users.get(self.username)
                    self._is_admin = user.type == 'rodsadmin'
                except:
                    self._is_admin = None
                    return False
        return self._is_admin

    @flaskcache.cache.memoize(timeout=3600, make_name=flaskcache.dep_userzone)
    def groups(self):
        session = UserManager().user(current_user).session()
        q = session.query(Group).filter( User.name == self.username )
        result = [ r[Group.name] for r in q ]
        return result

    @flaskcache.cache.memoize(timeout=3600, make_name=flaskcache.dep_userzone)
    def projects(self):
        session = UserManager().user(current_user).session()
        q = session.query(Group.name, UserMeta.value).filter(\
            Criterion('=', UserMeta.name, 'projectID'))
        grps = self.groups()
        usr_groups = [ r for r in q if r[Group.name] in grps ]

        my_projects = list(set([ r[UserMeta.value] for r in usr_groups ]))

        return my_projects

    @property
    def fullname(self):
        if self._fullname is None or self._fullname == self.username:
            self._fullname = cached_iqry.qusermetaval(self.username, ATTR_DISPLAYNAME, self.username)
        return self._fullname

    def store(self):
        """Store user in Flask session."""
        if 'user_data' not in session:
            session['user_data'] = {}
        stored: WebUserStoreDict = {
            'username': self.username,
            'encrypted_secret': self._encrypted_secret,
            # 'is_authenticated': self.is_authenticated,
            # 'is_admin': self.is_admin,
            # 'fullname': self.fullname,
            'env_tag': self.env_tag
        }
        session['user_data'][self.username] = stored
        session.modified = True

    @classmethod
    def retrieve(cls, username):
        data = cast(WebUserStoreDict, session.get('user_data', {}).get(username))
        if not data or any(field not in data for field in get_type_hints(WebUserStoreDict)):
            session.pop('user_data', None)
            return None
        try:
            env = get_flask_config()['IRODS_ENVS'][data['env_tag']]
            return cls(
                env["irods_config"],
                data["username"],
                data["encrypted_secret"],
                env['web_config'],
                data['env_tag'],
            )
        except UserAuthFailure:
            return None
        except Exception:
            logger.exception("Failed to restore user %s from session", username)
            return None

    def delete(self):
        session.get('user_data', {}).pop(self.username, None)
        session.modified = True
        # UserManager().remove(self)


    # def validate_irods_session(self):
    #     logger.debug(f'Validate session for user {self.username}')
    #     try:
    #         # we cannot use the session in the sessionmanager, as it is identified by the username only
    #         # to check the credentials, we need to make a new session with the password of this webuser.

    #         # Create iRODS session and verify if root collection can be retrieved
    #         env_config = current_app.config["IRODS_ENVS"].get(self.environment, None) or {}
    #         scheme = env_config.get("authentication_scheme", "pam_password")
    #         use_pam = scheme == "pam_password"
    #         check_pw_session = create_session(env_config, self, use_pam=use_pam)
    #         if use_pam:
    #             # Get the temporary password from our custom Connection class
    #             conn = Connection2(check_pw_session.pool, check_pw_session.pool.account)
    #             # Store the temporary password
    #             self._encrypted_native_password = encrypt(conn.native_password)
    #         else:
    #             # native password is the credential. touch home path to verify authentication
    #             check_pw_session.collections.get(f"/{env_config.get('zone')}/home/{self.username}")
    #             self._encrypted_native_password = None
    #         self._is_authenticated = True
    #         check_pw_session.cleanup()
    #         # Remove old sessions
    #         irods_manager.remove(self)
    #         return True
    #     except Exception as e:
    #         logging.exception(f"Authentication (session validation) failed for user {self.username} on {self.environment}")
    #         irods_manager.remove(self)
    #     return False


    def get_id(self) -> str:
        return self.username
