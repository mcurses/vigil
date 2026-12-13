"""Kept sessions: one interactive program held on a pseudo-terminal that a person joins with `vigil attach`.

A kept agent job (`kind = "agent"`, `keepalive = true`) runs one interactive Claude Code session. Nobody sits at it, so
something must hold its terminal while nobody looks, and let a person join and leave it. This module is that holder,
run inside the job's own wrapper (the process launchd or systemd keeps alive): no daemon beyond the job itself.

Why vigil's own holder and not tmux (the open choice of the keep-alive design):
- tmux is often not installed, and vigil installs nothing. A kept job that only works where tmux is would be refused on
  most Macs, and the person would be sent to install a terminal multiplexer for one feature.
- The socket decides who may type as the person into a session that acts as them. Here that is one rule in a few
  lines vigil can test: the socket lives in the job's private state directory (0700), is made 0600, and every
  connection is asked for its peer's user id (LOCAL_PEERCRED on macOS, SO_PEERCRED on Linux); a peer that is not this
  user, or whose id cannot be read, is closed before a byte reaches the session. tmux's socket is shared by every
  session of its server, has commands of its own (send-keys, capture-pane) a peer could use to read or type, and its
  rules live in another program's version.
- It holds one program and nothing else: no windows, no command language, no scrollback beyond the screen the program
  redraws itself on attach (it is sent SIGWINCH). About 250 lines, standard library only (pty, socket, select).
`vigil attach <project>/<job>` is the one interface other programs use; the holder behind it can change (to tmux, or
anything else) without a caller noticing.

The wire: the holder sends the program's output as is. The client sends frames: one type byte, two length bytes (big
endian), the payload; `d` is input for the program, `w` the window size (rows, columns as two unsigned shorts). The
holder never types into the session and never reads its screen: it passes bytes between the program and the one person
attached. A second attach takes the session over and the first is told it was detached.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import select
import signal
import socket
import stat
import struct
import sys
import termios
from pathlib import Path

DETACH = b"\x1c"  # Ctrl-\ , as dtach: the client leaves, the session keeps running
DETACH_WORDS = "Ctrl-\\"
EXIT_DETACHED, EXIT_ENDED, EXIT_REFUSED = 0, 3, 1
SOCKET_NAME = "session.sock"
_FRAME = struct.Struct(">cH")
_STOP_GRACE_S = 10
# the longest one write to the attached client may take: a client that stops reading (Ctrl-Z on `vigil attach`, a hung
# ssh, a process that connects and never reads) is detached after it, so the session keeps drawing and a stop is seen
_SEND_TIMEOUT_S = 2.0
_DEFAULT_SIZE = (40, 120)


class HolderError(RuntimeError):
    pass


def socket_path(project: str, job: str) -> Path:
    from vigil import state

    return state.job_dir(project, job) / SOCKET_NAME


@contextlib.contextmanager
def _in_dir(d: Path):
    """A socket's path is limited to about 100 bytes, and a state directory can be longer: bind and connect use the
    bare name from inside its directory, and the working directory is put back after."""
    back = os.open(".", os.O_RDONLY)
    try:
        os.chdir(d)
        yield
    finally:
        os.fchdir(back)
        os.close(back)


def peer_uid(conn: socket.socket) -> int | None:
    """The user id of the process at the other end of a unix socket, from the kernel; None when it cannot be read."""
    try:
        if sys.platform == "darwin":
            # struct xucred: u_int cr_version; uid_t cr_uid; ... (SOL_LOCAL 0, LOCAL_PEERCRED 1)
            raw = conn.getsockopt(0, 0x001, 76)
            version, uid = struct.unpack_from("=II", raw)
            return uid if version == 0 else None
        if hasattr(socket, "SO_PEERCRED"):
            _pid, uid, _gid = struct.unpack("=iII", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            return uid
    except (OSError, struct.error):
        return None
    return None


def frame(kind: bytes, payload: bytes) -> bytes:
    out = b""
    for i in range(0, len(payload) or 1, 0xFFFF):
        part = payload[i:i + 0xFFFF]
        out += _FRAME.pack(kind, len(part)) + part
    return out


def _frames(buf: bytearray):
    """Take whole frames off the front of `buf`: (kind, payload) each."""
    while len(buf) >= _FRAME.size:
        kind, n = _FRAME.unpack_from(buf)
        if len(buf) < _FRAME.size + n:
            return
        payload = bytes(buf[_FRAME.size:_FRAME.size + n])
        del buf[:_FRAME.size + n]
        yield kind, payload


def _set_size(fd: int, rows: int, cols: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _listen(path: Path) -> socket.socket:
    """The session's socket, 0600 in the job's 0700 directory. A socket file left by a holder that died is removed
    (the job's lock says no other holder runs); anything else at the path is refused, never removed."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if not stat.S_ISSOCK(st.st_mode):
            raise HolderError(f"{path} exists and is not a socket; not removing it")
        path.unlink()
    d = path.parent
    dst = os.lstat(d)
    if dst.st_uid != os.getuid() or stat.S_IMODE(dst.st_mode) & 0o077:
        raise HolderError(f"{d} is not private to this user (0700); the session's socket is not made there")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        with _in_dir(d):
            s.bind(path.name)
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    s.listen(4)
    return s


def serve(argv: list[str], cwd: str, env: dict, sock: Path, should_stop, on_start=None, log=None) -> int:
    """Start `argv` on a new pseudo-terminal in `cwd` and hold it until it exits or `should_stop()` turns true (then it
    is sent SIGHUP, then SIGKILL after a grace); returns its exit code (128 + signal when a signal ended it).
    `on_start(pid)` is called once it runs. While it runs, one person at a time is attached through `sock`."""
    listener = _listen(sock)
    try:
        pid, master = _spawn(argv, cwd, env)
    except BaseException:
        listener.close()
        _unlink(sock)
        raise
    if on_start:
        on_start(pid)
    client: socket.socket | None = None
    inbuf = bytearray()
    status = None
    stopping_since = None
    try:
        while status is None:
            if stopping_since is None and should_stop():
                stopping_since = _now()
                _signal_group(pid, signal.SIGHUP)
                _signal_group(pid, signal.SIGTERM)
            elif stopping_since is not None and _now() - stopping_since > _STOP_GRACE_S:
                _signal_group(pid, signal.SIGKILL)
            watch = ([master] if master >= 0 else []) + [listener] + ([client] if client else [])
            try:
                ready, _, _ = select.select(watch, [], [], 0.25)
            except InterruptedError:
                ready = []
            if master in ready:
                try:
                    data = os.read(master, 65536)
                except OSError as e:  # EIO: the program's side of the terminal closed
                    data = b"" if e.errno in (errno.EIO, errno.EBADF) else None
                if data:
                    if client is not None:
                        try:
                            client.sendall(data)
                        except OSError as e:
                            if isinstance(e, TimeoutError) and log:
                                log.write(f"# vigil: detached a terminal that took no output for {_SEND_TIMEOUT_S:g} s\n")
                                log.flush()
                            client = _drop(client)
                elif data == b"":
                    master = _close_fd(master)
            if listener in ready:
                before, client = client, _accept(listener, client, master, pid, log)
                if client is not before:
                    inbuf = bytearray()
            if client is not None and client in ready:
                try:
                    got = client.recv(65536)
                except OSError:
                    got = b""
                if not got:
                    client = _drop(client)
                else:
                    inbuf += got
                    for kind, payload in _frames(inbuf):
                        if kind == b"d" and master >= 0:
                            _write_all(master, payload)
                        elif kind == b"w" and len(payload) == 4 and master >= 0:
                            rows, cols = struct.unpack(">HH", payload)
                            if rows and cols:
                                _set_size(master, rows, cols)
                                _signal_group(pid, signal.SIGWINCH)
            done, st = os.waitpid(pid, os.WNOHANG)
            if done:
                status = st
            elif master < 0:
                _, status = os.waitpid(pid, 0)
    finally:
        _signal_group(pid, signal.SIGHUP)  # what the program left in its group goes with it
        if status is None:  # an exception left the loop: the program does not outlive its holder
            _signal_group(pid, signal.SIGKILL)
            with contextlib.suppress(ChildProcessError):
                os.waitpid(pid, 0)
        if client is not None:
            _drop(client)
        listener.close()
        _unlink(sock)
        if master >= 0:
            _close_fd(master)
    return os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)


def _spawn(argv: list[str], cwd: str, env: dict) -> tuple[int, int]:
    """fork onto a new pseudo-terminal, as a session and process group leader of its own; the child execs argv."""
    master, slave = os.openpty()
    _set_size(slave, *_DEFAULT_SIZE)
    pid = os.fork()
    if pid == 0:  # the child: nothing here may return into the holder's code
        try:
            os.close(master)
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
            for fd in (0, 1, 2):
                os.dup2(slave, fd)
            if slave > 2:
                os.close(slave)
            os.closerange(3, 256)
            os.chdir(cwd)
            for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGPIPE):
                signal.signal(s, signal.SIG_DFL)
            os.execve(argv[0], argv, env)
        except BaseException as e:  # noqa: BLE001 - the child must never return
            with contextlib.suppress(Exception):
                os.write(2, f"vigil: could not start {argv[0]}: {e}\r\n".encode())
        os._exit(127)
    os.close(slave)
    return pid, master


def _accept(listener: socket.socket, client, master: int, pid: int, log):
    """A new connection: only this user's; it takes the session over from the one attached before."""
    try:
        conn, _ = listener.accept()
    except OSError:
        return client
    if peer_uid(conn) != os.getuid():
        if log:
            log.write("# vigil: refused an attach from another user (or one whose user could not be read)\n")
            log.flush()
        _drop(conn)
        return client
    conn.settimeout(_SEND_TIMEOUT_S)  # every write to it is bounded; reads come only after select says ready
    if client is not None:
        with contextlib.suppress(OSError):
            client.sendall(b"\r\n[vigil: another terminal attached to this session; detached here]\r\n")
        _drop(client)
    with contextlib.suppress(OSError):
        conn.sendall(b"\x1b[H\x1b[2J")  # a clean screen: the program redraws on the SIGWINCH the size frame brings
    if master >= 0:
        _signal_group(pid, signal.SIGWINCH)
    return conn


def _write_all(fd: int, data: bytes) -> None:
    while data:
        try:
            n = os.write(fd, data)
        except InterruptedError:
            continue
        except OSError:
            return
        data = data[n:]


def _drop(conn) -> None:
    with contextlib.suppress(OSError):
        conn.close()
    return None


def _close_fd(fd: int) -> int:
    with contextlib.suppress(OSError):
        os.close(fd)
    return -1


def _unlink(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        path.unlink()


def _signal_group(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def _now() -> float:
    import time

    return time.monotonic()


# --- the client: `vigil attach` ---------------------------------------------------------------------------------------

def connect(sock: Path) -> socket.socket:
    """A connection to a held session; OSError (FileNotFoundError, ConnectionRefusedError) when none is held there."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        with _in_dir(sock.parent):
            s.connect(sock.name)
    except OSError:
        s.close()
        raise
    return s


def _size_of(fd: int) -> tuple[int, int] | None:
    try:
        rows, cols, _x, _y = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
    except OSError:
        return None
    return (rows, cols) if rows and cols else None


def attach(conn: socket.socket, stdin: int = 0, stdout: int = 1, raw: bool = True) -> int:
    """Join the person's terminal to the held session until they press the detach key (EXIT_DETACHED) or the session
    ends (EXIT_ENDED). `raw`: put the terminal in raw mode for the time, and send its size now and at every resize."""
    import tty

    saved = termios.tcgetattr(stdin) if raw else None
    old_winch = None

    def send_size(*_a):
        size = _size_of(stdin)
        if size:
            with contextlib.suppress(OSError):
                conn.sendall(frame(b"w", struct.pack(">HH", *size)))

    try:
        if raw:
            tty.setraw(stdin)
            old_winch = signal.signal(signal.SIGWINCH, send_size)
        send_size()
        while True:
            try:
                ready, _, _ = select.select([stdin, conn], [], [])
            except InterruptedError:
                continue
            if conn in ready:
                data = conn.recv(65536)
                if not data:
                    return EXIT_ENDED
                _write_all(stdout, data)
            if stdin in ready:
                data = os.read(stdin, 4096)
                if not data:  # the input ended: leave the session as a detach does
                    return EXIT_DETACHED
                if DETACH in data:
                    before = data.split(DETACH, 1)[0]
                    if before:
                        conn.sendall(frame(b"d", before))
                    return EXIT_DETACHED
                conn.sendall(frame(b"d", data))
    finally:
        if old_winch is not None:
            signal.signal(signal.SIGWINCH, old_winch)
        if saved is not None:
            termios.tcsetattr(stdin, termios.TCSAFLUSH, saved)
        _drop(conn)
