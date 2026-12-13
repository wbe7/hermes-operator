"""Restore declared leaves before every gateway exec; never replace the user's home."""
import copy
import json
import os
from pathlib import Path
import tempfile


def leaves(value, prefix=()):
    if isinstance(value, dict) and value:
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError('invalid configuration key')
            yield from leaves(child, prefix + (key,))
    elif prefix:
        yield prefix, value


def merge_config(current: dict, desired: dict, previous_paths: set[tuple[str, ...]]) -> dict:
    if not isinstance(current, dict) or not isinstance(desired, dict):
        raise ValueError('configuration must be an object')
    result = copy.deepcopy(current)
    desired_leaves = dict(leaves(desired))
    def remove(path):
        node = result
        parents = []
        for key in path[:-1]:
            if not isinstance(node.get(key), dict):
                return
            parents.append((node, key))
            node = node[key]
        node.pop(path[-1], None)
        for parent, key in reversed(parents):
            if not parent[key]:
                del parent[key]
    for path in sorted(previous_paths, key=len, reverse=True):
        if path not in desired_leaves:
            remove(path)
    for path, value in desired_leaves.items():
        node = result
        for index, key in enumerate(path[:-1]):
            if key in node and not isinstance(node[key], dict):
                if path[:index + 1] not in previous_paths:
                    raise ValueError('configuration ownership collision')
                node[key] = {}
            node = node.setdefault(key, {})
        old = node.get(path[-1])
        if isinstance(old, dict) and old and old != value and path not in previous_paths:
            raise ValueError('configuration ownership collision')
        if value is None:
            remove(path)
        else:
            node[path[-1]] = copy.deepcopy(value)
    return result


def normalize_stt_containers(current: dict, desired: dict) -> dict:
    """Pinned Hermes treats null STT containers as empty; keep other collisions."""
    result = copy.deepcopy(current)
    if isinstance(desired.get('stt'), dict):
        if 'stt' in result and result['stt'] is None:
            result['stt'] = {}
        stt = result.get('stt')
        if isinstance(stt, dict) and isinstance(desired['stt'].get('openai'), dict):
            if 'openai' in stt and stt['openai'] is None:
                stt['openai'] = {}
    return result


def normalize_tts_containers(current: dict, desired: dict) -> dict:
    result = copy.deepcopy(current)
    for key in ('tts', 'voice'):
        if isinstance(desired.get(key), dict) and key in result and result[key] is None:
            result[key] = {}
    tts = result.get('tts')
    if isinstance(tts, dict) and isinstance(desired.get('tts'), dict) and isinstance(desired['tts'].get('openai'), dict):
        if 'openai' in tts and tts['openai'] is None:
            tts['openai'] = {}
    return result


def restore_voice_modes(home: Path, descriptor: dict):
    import re
    mode, chats = descriptor.get('mode'), descriptor.get('chats')
    if mode not in ('off', 'voice_only', 'all') or not isinstance(chats, list):
        raise ValueError('invalid managed voice modes')
    if any(not isinstance(chat, str) or not re.fullmatch(r'-?[1-9][0-9]*', chat) for chat in chats):
        raise ValueError('invalid managed voice chat')
    # This file holds only delivery preferences, never conversation history.
    # Replacing it retires overrides for removed chats as well as /voice edits.
    atomic_write(home / 'gateway_voice_mode.json', json.dumps({'telegram:' + chat: mode for chat in chats}, sort_keys=True))


def atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.restore-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _manifest(path):
    return json.loads(path.read_text()) if path.exists() else {'ownedPaths': [], 'ownedEnv': []}


def _resolve(value, credentials):
    if isinstance(value, dict):
        if set(value) == {'credential'}:
            return credentials[value['credential']]
        return {key: _resolve(child, credentials) for key, child in value.items()}
    if isinstance(value, list):
        return [_resolve(child, credentials) for child in value]
    return value



def _config_credentials(value, credentials, env, names):
    """Keep credentials behind one-pass YAML env refs; literal ${...} stays literal."""
    import hashlib
    if isinstance(value, dict):
        if set(value) == {'credential'}:
            name = value['credential']
            key = names.get(name) or ('HERMES_OPERATOR_CREDENTIAL_' + hashlib.sha256(name.encode()).hexdigest()[:16].upper())
            if key in env and env[key] != credentials[name]:
                raise ValueError('credential environment collision')
            env[key] = credentials[name]
            return '${' + key + '}'
        return {key: _config_credentials(child, credentials, env, names) for key, child in value.items()}
    if isinstance(value, list):
        return [_config_credentials(child, credentials, env, names) for child in value]
    return value

def _restore(home: Path, bundle: dict, credentials: dict[str, str]) -> None:
    try:
        import hermes_yaml as yaml
    except ImportError:
        import yaml
    from adapters.v20260914 import reset_model_overrides, reset_provider_credentials, reset_channel_overrides, normalize_reasoning_map, normalize_model_config, reset_telegram_pairing
    try:
        if bundle['schema'] != 1 or bundle['release'] not in ('v2026.9.14', 'v1.0.3'):
            raise ValueError()
        env = _resolve(bundle['env'], credentials)
        if set(env) != set(bundle['ownedEnv']):
            raise ValueError()
        names = {value['credential']: key for key, value in bundle['env'].items()
                 if isinstance(value, dict) and set(value) == {'credential'}}
        desired = _config_credentials(bundle['config'], credentials, env, names)
        owned = {tuple(path) for path in bundle['ownedPaths']}
        if set(dict(leaves(desired))) != owned:
            raise ValueError()
        manifests = [_manifest(home / '.operator' / name) for name in ('committed.json', 'pending.json')]
        previous = {tuple(path) for manifest in manifests for path in manifest['ownedPaths']}
        previous_env = set(env) | {key for manifest in manifests for key in manifest['ownedEnv']}
        config_path = home / 'config.yaml'
        current = yaml.safe_load(config_path.read_text()) if config_path.exists() else {}
        current = normalize_reasoning_map(current or {}, desired)
        current = normalize_model_config(current, desired)
        current = normalize_stt_containers(current, desired)
        current = normalize_tts_containers(current, desired)
        merged = merge_config(current, desired, previous)
        env_path = home / '.env'
        current_env = read_dotenv(env_path)
        for key in previous_env:
            current_env.pop(key, None)
        current_env.update(env)
        for key in RESERVED_ENV:
            current_env.pop(key, None)
        if any(not isinstance(key, str) or not key.replace('_', 'a').isalnum() for key in current_env):
            raise ValueError()
        pending = {'ownedPaths': [list(path) for path in sorted(previous | owned)], 'ownedEnv': sorted(previous_env)}
        atomic_write(home / '.operator/pending.json', json.dumps(pending))
        reset_model_overrides(home)
        reset_telegram_pairing(home, desired)
        reset_provider_credentials(home, merged)
        reset_channel_overrides(merged)
        # v1.0.3 merges these aliases after gateway.platforms. Restore managed
        # keys in existing aliases, preserving unrelated user preferences.
        for name, managed in desired.get('gateway', {}).get('platforms', {}).items():
            for section in (merged.get('platforms', {}), merged.get('gateway', {})):
                if name not in section:
                    continue
                alias = section[name]
                for key in ('enabled', 'token'):
                    if key in managed and key in alias:
                        alias[key] = managed[key]
                for key, value in managed.get('extra', {}).items():
                    if key in alias:
                        alias[key] = value
                    if key in alias.get('extra', {}):
                        alias['extra'][key] = value
        if "voice" in bundle:
            restore_voice_modes(home, bundle["voice"])
        legacy_path = home / 'gateway.json'
        if legacy_path.exists():
            legacy = json.loads(legacy_path.read_text())
            reset_channel_overrides(legacy)
            # The pinned YAML->gateway bridge omits stt_enabled. Its legacy
            # flat alias otherwise beats the new nested stt.enabled value.
            for flag in ('stt_enabled', 'stt_echo_transcripts'):
                if flag in desired:
                    legacy[flag] = desired[flag]
            atomic_write(legacy_path, json.dumps(legacy))
        atomic_write(config_path, yaml.safe_dump(merged, allow_unicode=True))
        def quote(value):
            # Hermes 1.x expands even single-quoted dotenv assignments. Use
            # a one-pass dollar expansion so literal placeholders survive.
            value = str(value).replace('${', DOLLAR + '{')
            return "'" + value.replace('\\', '\\\\').replace("'", "\\'") + "'"
        # Provider-specific readers can also consume raw dotenv text. Keep
        # managed literals that contain placeholders out of both parsers.
        literals = {k: current_env.pop(k) for k in env
                    if k in current_env and '${' in str(current_env[k])}
        atomic_write(home / '.operator/literals.json', json.dumps(literals))
        atomic_write(env_path, ENV_HEADER + ''.join(key + '=' + quote(value) + '\n' for key, value in sorted(current_env.items()) if value is not None))
        if yaml.safe_load(config_path.read_text()) != merged:
            raise ValueError()
        committed = {'ownedPaths': bundle['ownedPaths'], 'ownedEnv': sorted(env)}
        atomic_write(home / '.operator/committed.json', json.dumps(committed))
        (home / '.operator/pending.json').unlink()
    except Exception:
        raise RuntimeError('startup restore failed; gateway was not started') from None



# These determine bootstrap/service identity rather than user provider preferences.
ENV_HEADER = '# hermes-operator literal dotenv v1\n'
DOLLAR = '${HERMES_OPERATOR_DOLLAR:-$}'
RESERVED_ENV = frozenset({'HERMES_OPERATOR_DOLLAR', 'HOME', 'HERMES_HOME', 'HERMES_PROFILE', 'HERMES_DEFAULT_PROFILE',
    'PYTHONPATH', 'PYTHONHOME', 'PYTHON_DOTENV_DISABLED', 'GATEWAY_MULTIPLEX_PROFILES',
    'MESSAGING_CWD', 'TERMINAL_CWD'})


def fix_service_environment(home):
    for key in RESERVED_ENV:
        os.environ.pop(key, None)
    os.environ.update(HOME=str(home), HERMES_HOME=str(home),
                      GATEWAY_MULTIPLEX_PROFILES='false', PYTHON_DOTENV_DISABLED='1')


def load_runtime_environment(home):
    values = read_dotenv(home / '.env')
    literals = home / '.operator/literals.json'
    if literals.exists():
        values.update(json.loads(literals.read_text()))
    for key, value in values.items():
        if value is not None and key not in RESERVED_ENV:
            os.environ[key] = value
    fix_service_environment(home)


def read_dotenv(path):
    """Reject corrupt bindings without logging their contents or interpolating values."""
    from dotenv.parser import parse_stream
    if not path.exists():
        return {}
    with path.open() as stream:
        encoded = stream.readline() == ENV_HEADER
        stream.seek(0)
        bindings = list(parse_stream(stream))
    if any(binding.error for binding in bindings):
        raise RuntimeError('startup restore failed; gateway was not started')
    return {b.key: b.value.replace(DOLLAR + '{', '${') if encoded and b.value else b.value
            for b in bindings if b.key is not None}


def acquire_startup_lock(home):
    """Nonblocking local lock, inherited by gateway exec; never take over a live owner."""
    import fcntl
    # Validate before even creating the lock directory/file on first adoption.
    read_dotenv(home / '.env')
    lock_dir = home / '.operator'
    lock_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_dir / 'startup.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Also refuse a live gateway started outside this wrapper.
        if (home / 'gateway.pid').exists() or (home / 'gateway_state.json').exists():
            from gateway.status import live_gateway_pid_for_home
            if live_gateway_pid_for_home(home) is not None:
                raise RuntimeError()
        os.set_inheritable(fd, True)
        return fd
    except Exception:
        os.close(fd)
        raise RuntimeError('startup lock unavailable; gateway was not started') from None


def restore(home: Path, bundle: dict, credentials: dict[str, str]) -> None:
    fd = acquire_startup_lock(home)
    try:
        _restore(home, bundle, credentials)
    finally:
        os.close(fd)

def main():
    import argparse
    import sys
    # python -I removes PYTHONPATH and current-directory imports. Only these trusted,
    # read-only directories are added; /opt/data and workspace never enter sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.path.insert(1, '/opt/hermes')
    parser = argparse.ArgumentParser()
    parser.add_argument('--bundle', default='/operator/config/input.json')
    parser.add_argument('--credentials', default='/operator/credentials')
    parser.add_argument('--restore-only', action='store_true')
    args = parser.parse_args()
    try:
        home = Path('/opt/data')
        fix_service_environment(home)
        startup_fd = acquire_startup_lock(home)
        bundle = json.loads(Path(args.bundle).read_text())
        names = set()
        def references(value):
            if isinstance(value, dict):
                if set(value) == {'credential'}:
                    names.add(value['credential'])
                else:
                    for child in value.values(): references(child)
            elif isinstance(value, list):
                for child in value: references(child)
        references(bundle)
        if any(not isinstance(name, str) or not name or Path(name).name != name or name in ('.', '..') for name in names):
            raise ValueError()
        credentials = {name: (Path(args.credentials)/name).read_text() for name in names}
        _restore(home, bundle, credentials)
        load_runtime_environment(home)
        (home/'workspace').mkdir(parents=True, exist_ok=True)
        os.chdir(home/'workspace')
        from tools.skills_sync import sync_skills
        sync_skills(quiet=True)
        if args.restore_only:
            os.close(startup_fd)
            return
    except Exception:
        print('startup restore failed; gateway was not started', file=sys.stderr)
        raise SystemExit(1) from None
    fix_service_environment(home)
    from supervisor import channels, supervise
    declared = channels(bundle)
    cli = ['/opt/hermes/.venv/bin/python', '-I', '-c', 'import sys; sys.path.insert(0,"/opt/hermes"); from hermes_cli.main import main; main()']
    gateway = cli + ['gateway', 'run', '--no-supervise']
    if declared['web']:
        dashboard = cli + ['dashboard', '--host', '0.0.0.0', '--port', '9119', '--no-open', '--skip-build', '--isolated']
        raise SystemExit(supervise({'gateway': gateway, 'dashboard': dashboard}, startup_fd=startup_fd))
    os.execv(gateway[0], gateway)


if __name__ == '__main__':
    main()
