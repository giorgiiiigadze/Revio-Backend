"""Run with REDIS_URL pointing at disposable Redis and PYTHONPATH=. from backend.
Verifies worker-shared throttling and production configuration without database access.
"""
import os, subprocess, sys, uuid
key='audit-'+uuid.uuid4().hex
env=dict(os.environ, DJANGO_SETTINGS_MODULE='config.settings')
script='import django; django.setup(); from django.core.cache import cache; '
subprocess.run([sys.executable,'-c',script+f'cache.set({key!r}, "shared", 60)'],env=env,check=True)
subprocess.run([sys.executable,'-c',script+f'assert cache.get({key!r}) == "shared"; cache.delete({key!r}); print("PASS Redis state shared across independent processes")'],env=env,check=True)
identity=uuid.uuid4().int
setup = script + 'from types import SimpleNamespace; from rest_framework.throttling import ScopedRateThrottle; from django.conf import settings; ScopedRateThrottle.THROTTLE_RATES["source_create"]="1/hour"; ' + f'request=SimpleNamespace(user=SimpleNamespace(is_authenticated=True, pk={identity}), META={{}}); view=SimpleNamespace(throttle_scope="source_create"); '
subprocess.run([sys.executable,'-c',setup+'assert ScopedRateThrottle().allow_request(request, view)'],env=env,check=True)
subprocess.run([sys.executable,'-c',setup+'assert not ScopedRateThrottle().allow_request(request, view); print("PASS DRF quota shared across independent worker processes")'],env=env,check=True)
production = dict(env, DJANGO_DEBUG='False', REDIS_URL='')
result=subprocess.run([sys.executable,'-c','import django; django.setup()'],env=production,capture_output=True,text=True)
assert result.returncode and 'REDIS_URL is required' in result.stderr
print('PASS production rejects missing Redis configuration')
