"""Run the local viewer and refresh it when the sources change.

Web changes rebuild the static assets. Python and package changes restart the
server. Arguments are passed on to ``tm-builder view``.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
WEB = PROJECT / 'web'
RESTART = [PROJECT / 'python/src', WEB / 'package.json', WEB / 'package-lock.json']
REBUILD = [WEB / 'app', WEB / 'src', WEB / 'next.config.ts']


def snapshot(roots):
    files = {}
    for root in roots:
        for path in (root.rglob('*') if root.is_dir() else [root]):
            if path.suffix == '.pyc':
                continue
            try:
                if path.is_file():
                    files[path] = path.stat().st_mtime_ns
            except OSError:  # editors replace files while saving
                pass
    return files


def start(arguments):
    return subprocess.Popen([sys.executable, '-m', 'tm_builder.cli', 'view', *arguments],
                            env={**os.environ, 'TM_BUILDER_RELOAD': '1'})


def stop(server):
    server.terminate()
    try:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def main():
    arguments = sys.argv[1:]
    npm = shutil.which('npm') or 'npm'
    restart, rebuild = snapshot(RESTART), snapshot(REBUILD)
    server = start(arguments)
    if '--no-open' not in arguments:
        arguments = [*arguments, '--no-open']
    edited = False
    try:
        while True:
            time.sleep(1)
            # A server that dies before any edit never started properly (busy
            # port, for example). After an edit, wait for the next save.
            if not edited and server.poll() is not None:
                sys.exit(server.returncode)
            now_restart, now_rebuild = snapshot(RESTART), snapshot(REBUILD)
            edited = edited or now_restart != restart or now_rebuild != rebuild
            if now_restart != restart:
                print('Change detected, restarting the viewer…', flush=True)
                restart, rebuild = now_restart, now_rebuild
                stop(server)
                server = start(arguments)
            elif now_rebuild != rebuild:
                print('Change detected, rebuilding…', flush=True)
                rebuild = now_rebuild
                if subprocess.run([npm, 'run', 'build'], cwd=WEB).returncode:
                    print('Build failed. Fix the error and save again.', flush=True)
                elif server.poll() is not None:
                    server = start(arguments)
    except KeyboardInterrupt:
        pass
    finally:
        stop(server)


if __name__ == '__main__':
    main()
