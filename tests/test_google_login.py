"""Google OIDC security tests using signed RSA tokens and a disposable database."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from backend import main

gl, users, auth = main.google_login, main.userdb, main.auth
ORIGIN = 'https://encar.example.test'
CLIENT = '123456789-testclient.apps.googleusercontent.com'


class GoogleLoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.stack = ExitStack(); self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix='encar-google-test-'))
        self.stack.enter_context(patch.dict(os.environ, GOOGLE_CLIENT_ID=CLIENT, GOOGLE_ORIGIN=ORIGIN, PASSKEY_ORIGIN=''))
        for target, name, value in [(main.db.config, 'DB_BACKEND', 'sqlite'),
                (main.db.config, 'DB_PATH', str(Path(directory)/'test.db')), (main.db.config, 'APP_ENV', 'production'),
                (main.db, 'PH', '?'), (users, 'PH', '?'), (users, '_PG', False), (users, '_PK', 'INTEGER PRIMARY KEY AUTOINCREMENT')]:
            self.stack.enter_context(patch.object(target, name, value))
        self.key_mock = self.stack.enter_context(patch.object(gl.KEYS, 'get_signing_key_from_jwt', return_value=SimpleNamespace(key=self.key.public_key())))
        self.client = self.stack.enter_context(TestClient(main.app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
        self.uid = users.create_user('existing@example.test', auth.hash_password('password123'))
        self.headers = {'Authorization': 'Bearer ' + auth.make_token(self.uid)}

    def begin(self, purpose='login', password='', headers=None):
        r = self.client.post(gl.PATH+'/begin', json={'purpose': purpose, 'password': password}, headers=headers or {})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def token(self, options, key=None, **claims):
        now = int(time.time())
        payload = {'iss': 'https://accounts.google.com', 'aud': CLIENT, 'sub': 'google-subject-1',
                   'nonce': options['nonce'], 'iat': now, 'exp': now+3600,
                   'email': 'new@example.test', 'email_verified': True, **claims}
        return jwt.encode(payload, key or self.key, algorithm='RS256', headers={'kid': 'test-key'})

    def complete(self, token, headers=None, password='', client=None):
        return (client or self.client).post(gl.PATH+'/complete', json={'credential': token, 'password': password}, headers=headers or {})

    def signup(self):
        r = self.complete(self.token(self.begin()))
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_signup_repeat_login_and_changed_google_email_keep_same_account(self):
        first = self.signup(); uid = first['user']['id']
        self.assertFalse(first['user']['has_password']); self.assertTrue(first['user']['google_connected'])
        self.assertNotIn('password_hash', first['user'])
        users.add_favorite(uid, 42); users.set_note(uid, 42, 'private')
        second = self.complete(self.token(self.begin(), email='changed@example.test')).json()
        self.assertEqual(second['user']['id'], uid)
        self.assertEqual(users.list_favorite_ids(uid), [42]); self.assertEqual(users.get_note(uid,42),'private')
        self.assertEqual(self.client.post('/api/auth/login',json={'email':'new@example.test','password':'!google-only'}).status_code,401)

    def test_existing_email_never_links_automatically(self):
        r = self.complete(self.token(self.begin(), email='existing@example.test'))
        self.assertEqual(r.status_code,409)
        self.assertFalse(users.get_user(self.uid)['google_connected'])
        self.assertEqual(users._exec('SELECT COUNT(*) FROM users',fetch='one')[0],2-1)

    def test_explicit_link_preserves_data_and_password_and_rejects_other_owner(self):
        users.add_favorite(self.uid,42); users.set_note(self.uid,42,'mine')
        before = users.get_user_by_email('existing@example.test')
        proof = self.begin('link','password123',self.headers)
        r = self.complete(self.token(proof),self.headers)
        self.assertEqual(r.status_code,200,r.text); self.assertEqual(r.json()['user']['id'],self.uid)
        self.assertEqual(users.get_user_by_email('existing@example.test'),before)
        self.assertEqual(self.complete(self.token(self.begin())).json()['user']['id'],self.uid)
        other = users.create_user('another@example.test',auth.hash_password('password123'))
        header = {'Authorization':'Bearer '+auth.make_token(other)}
        r = self.complete(self.token(self.begin('link','password123',header)),header)
        self.assertEqual(r.status_code,409)
        self.assertEqual(users.list_favorite_ids(self.uid),[42]); self.assertEqual(users.get_note(self.uid,42),'mine')

    def test_bad_signature_issuer_audience_nonce_email_and_algorithm_rejected(self):
        proof = self.begin()
        for claims in [{'iss':'https://evil.test'},{'aud':'other'},{'azp':'other'},{'nonce':'wrong'},
                       {'email_verified':False},{'email_verified':'true'},{'email':'bad'}, {'sub':''},
                       {'exp':int(time.time())-1},{'iat':int(time.time())+600}]:
            self.assertEqual(self.complete(self.token(proof,**claims)).status_code,401,claims)
        self.assertEqual(self.complete(self.token(proof,key=self.other_key)).status_code,401)
        payload = jwt.decode(self.token(proof),options={'verify_signature':False})
        token = jwt.encode(payload,'known-test-secret',algorithm='HS256',headers={'kid':'test-key'})
        self.assertEqual(self.complete(token).status_code,401)
        del payload['nonce']
        self.assertEqual(self.complete(jwt.encode(payload,self.key,algorithm='RS256',headers={'kid':'test-key'})).status_code,401)

    def test_replay_cookie_tamper_expiry_and_other_browser_rejected(self):
        proof = self.begin(); token = self.token(proof); cookie = self.client.cookies.get(gl.COOKIE)
        other = self.stack.enter_context(TestClient(main.app,base_url=ORIGIN,headers={'Origin':ORIGIN}))
        self.assertEqual(self.complete(token,client=other).status_code,401)
        self.assertEqual(self.complete(token,headers={'Cookie':gl.COOKIE+'='+cookie+'x'}).status_code,401)
        body = json.loads(auth._unb64(cookie.split('.')[0])); body['iat']-=700; body['exp']-=700
        self.assertEqual(self.complete(token,headers={'Cookie':gl.COOKIE+'='+gl.seal(body)}).status_code,401)
        self.assertEqual(self.complete(token).status_code,200)
        self.assertEqual(self.complete(token,headers={'Cookie':gl.COOKIE+'='+cookie}).status_code,409)

    def test_origin_cookie_scope_and_disabled_configuration(self):
        for origin in ['', 'null', 'https://other.example']:
            self.assertEqual(self.client.post(gl.PATH+'/begin',json={},headers={'Origin':origin}).status_code,403)
        r = self.client.post(gl.PATH+'/begin',json={})
        for part in ['HttpOnly','Secure','SameSite=strict','Max-Age=600','Path=/api/auth/google']:
            self.assertIn(part,r.headers['set-cookie'])
        self.assertEqual(r.headers['cache-control'],'no-store')
        with patch.dict(os.environ,GOOGLE_CLIENT_ID='',GOOGLE_ORIGIN=''):
            self.assertFalse(self.client.get(gl.PATH+'/config').json()['enabled'])
            self.assertEqual(self.client.post(gl.PATH+'/begin',json={}).status_code,503)

    def test_link_requires_current_password_and_browser_session(self):
        for headers,password in [({},'password123'),(self.headers,'wrong')]:
            self.assertEqual(self.client.post(gl.PATH+'/begin',json={'purpose':'link','password':password},headers=headers).status_code,401)
        proof = self.begin('link','password123',self.headers)
        self.assertEqual(self.complete(self.token(proof)).status_code,401)
        users._exec('UPDATE users SET auth_version=1 WHERE id=?',[self.uid])
        self.assertEqual(self.complete(self.token(proof),self.headers).status_code,401)

    def test_logged_in_user_cannot_be_silently_switched(self):
        self.assertEqual(self.client.post(gl.PATH+'/begin',json={},headers=self.headers).status_code,409)
        self.assertEqual(self.complete(self.token(self.begin()),self.headers).status_code,409)

    def test_create_backup_password_requires_same_google_and_revokes_sessions(self):
        first = self.signup(); headers = {'Authorization':'Bearer '+first['token']}
        proof = self.begin('password',headers=headers)
        self.assertEqual(self.complete(self.token(proof,sub='other-sub'),headers,password='backup-password').status_code,409)
        self.assertEqual(self.complete(self.token(proof),headers,password='short').status_code,422)
        r = self.complete(self.token(proof),headers,password='backup-password')
        self.assertEqual(r.status_code,200,r.text); self.assertTrue(r.json()['user']['has_password'])
        self.assertFalse(users.session_is_current(first['user']['id'],0))
        self.assertEqual(self.client.post('/api/auth/login',json={'email':'new@example.test','password':'backup-password'}).status_code,200)
        fresh={'Authorization':'Bearer '+r.json()['token']}
        self.assertEqual(self.client.post(gl.PATH+'/begin',json={'purpose':'password'},headers=fresh).status_code,409)

    def test_disconnect_requires_password_keeps_data_and_revokes_sessions(self):
        self.complete(self.token(self.begin('link','password123',self.headers)),self.headers)
        users.add_favorite(self.uid,42)
        self.assertEqual(self.client.request('DELETE',gl.PATH,json={'password':'wrong'},headers=self.headers).status_code,401)
        r = self.client.request('DELETE',gl.PATH,json={'password':'password123'},headers=self.headers)
        self.assertEqual(r.status_code,200,r.text); self.assertFalse(r.json()['user']['google_connected'])
        self.assertFalse(users.session_is_current(self.uid,0)); self.assertEqual(users.list_favorite_ids(self.uid),[42])
        # The same external subject now creates a separate account, never reclaims the old ID.
        self.assertNotEqual(self.signup()['user']['id'],self.uid)

    def test_recovery_revokes_google_and_pending_link(self):
        self.complete(self.token(self.begin('link','password123',self.headers)),self.headers)
        before = users.get_user_by_email('existing@example.test')
        users.reset_password(before,auth.hash_password('new-password'))
        self.assertFalse(users.get_user(self.uid)['google_connected'])
        self.assertFalse(users.session_is_current(self.uid,0))
        self.assertEqual(self.complete(self.token(self.begin(),email='existing@example.test')).status_code,409)

    def test_provider_unavailable_fails_closed_without_user_mutation(self):
        proof=self.begin(); before=users._exec('SELECT COUNT(*) FROM users',fetch='one')
        self.key_mock.side_effect=jwt.PyJWKClientConnectionError('network unavailable')
        self.assertEqual(self.complete(self.token(proof)).status_code,503)
        self.assertEqual(users._exec('SELECT COUNT(*) FROM users',fetch='one'),before)

    def test_schema_is_additive_and_configuration_fails_closed(self):
        before=users.get_user_by_email('existing@example.test'); users.init(); users.init()
        self.assertEqual(users.get_user_by_email('existing@example.test'),before)
        for client,origin in [(CLIENT,''),('',ORIGIN),(CLIENT,'http://evil.test'),(CLIENT,ORIGIN+'/path'),('bad',ORIGIN)]:
            with patch.dict(os.environ,GOOGLE_CLIENT_ID=client,GOOGLE_ORIGIN=origin):
                with self.assertRaises(RuntimeError): gl.settings()


if __name__ == '__main__': unittest.main()
