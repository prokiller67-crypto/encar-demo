"""Disposable localhost Google-flow fixture; synthetic identity, never shipped."""
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    with tempfile.TemporaryDirectory(prefix='encar-google-browser-') as directory:
        os.environ.update(DB_BACKEND='sqlite',DB_PATH=str(Path(directory)/'test.db'),APP_ENV='development',
            APP_SECRET='isolated-google-fixture-never-production',PASSKEY_ORIGIN='',
            GOOGLE_CLIENT_ID='123456789-testclient.apps.googleusercontent.com',GOOGLE_ORIGIN='http://localhost:8143')
        import jwt
        import uvicorn
        from cryptography.hazmat.primitives.asymmetric import rsa
        from fastapi import Request
        from backend import main as api
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        api.google_login.KEYS=SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key()))
        api.storage.init(); api.userdb.init()
        api.userdb.create_user('existing@example.test',api.auth.hash_password('password123'))
        api.storage.upsert_cars([{'id':1,'make':'Test','model':'Synthetic car','price':100,'year':2020}])
        # Add the test route before the catch-all frontend mount.
        from fastapi import APIRouter
        fixture=APIRouter()
        @fixture.post('/fixture/credential')
        async def credential(request: Request):
            data=await request.json(); now=int(time.time())
            claims={'iss':'https://accounts.google.com','aud':os.environ['GOOGLE_CLIENT_ID'],
                    'sub':data.get('sub','fixture-google-user'),'email':data.get('email','google@example.test'),
                    'email_verified':True,'iat':now,'exp':now+3600,'nonce':data['nonce']}
            return {'credential':jwt.encode(claims,key,algorithm='RS256',headers={'kid':'fixture'})}
        api.app.router.routes[0:0]=fixture.routes
        print('Synthetic Google fixture: http://localhost:8143; no real Google sign-in',flush=True)
        uvicorn.run(api.app,host='127.0.0.1',port=8143,log_level='warning')


if __name__=='__main__': main()
