"""Single Instance через WinAPI named pipe + QLocalServer/QLocalSocket."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PyQt6.QtCore import QCoreApplication, QEventLoop, QObject, pyqtSignal
from PyQt6.QtNetwork import QLocalServer, QLocalSocket

SERVER_NAME = "Timeroff_SingleInstance_IPC"
SHOW_COMMAND = b"SHOW"
SHOW_MESSAGE = SHOW_COMMAND + b"\n"

_PIPE_PATH = rf"\\.\pipe\{SERVER_NAME}"
_OPEN_EXISTING = 3
_ERROR_FILE_NOT_FOUND = 2
CONNECT_TIMEOUT_MS = 500
MAX_BUFFER_BYTES = 4096


def _kernel32() -> ctypes.WinDLL:
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _pipe_in_use() -> bool:
    """Проверяет наличие живого экземпляра, не открывая новое соединение к серверу.

    CreateFileW с нулевым доступом лишь проверяет существование named pipe.
    """
    kernel32 = _kernel32()
    create_file = kernel32.CreateFileW
    create_file.restype = wintypes.HANDLE
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    handle = create_file(_PIPE_PATH, 0, 0, None, _OPEN_EXISTING, 0, None)
    invalid = wintypes.HANDLE(-1).value
    if handle != invalid:
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        close_handle(handle)
        return True
    return ctypes.get_last_error() != _ERROR_FILE_NOT_FOUND


def wake_first_instance() -> None:
    """Синхронно шлёт SHOW первому экземпляру: второй процесс не запускает event loop."""
    socket = QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if not socket.waitForConnected(CONNECT_TIMEOUT_MS):
        return
    socket.write(SHOW_MESSAGE)
    socket.flush()
    app = QCoreApplication.instance()
    if app is not None and socket.bytesToWrite() > 0:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
    socket.waitForBytesWritten(CONNECT_TIMEOUT_MS)
    socket.disconnectFromServer()


class SingleInstance(QObject):
    """Владелец сервера первого экземпляра; второй экземпляр шлёт SHOW и выходит."""

    show_requested = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._server: QLocalServer | None = None

    def listen(self) -> bool:
        """Становится первым экземпляром. False — жив другой процесс с тем же сервером."""
        if self._server is not None:
            return True
        if _pipe_in_use():
            return False
        QLocalServer.removeServer(SERVER_NAME)
        server = QLocalServer(self)
        if not server.listen(SERVER_NAME):
            server.deleteLater()
            return False
        server.newConnection.connect(self._on_new_connection)
        self._server = server
        return True

    def release(self) -> None:
        if self._server is None:
            return
        self._server.close()
        self._server.deleteLater()
        self._server = None
        QLocalServer.removeServer(SERVER_NAME)

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                break
            self._read_command(socket)

    def _read_command(self, socket: QLocalSocket) -> None:
        buffer = bytearray()

        def on_ready() -> None:
            buffer.extend(bytes(socket.readAll()))
            while b"\n" in buffer:
                line, _, rest = buffer.partition(b"\n")
                buffer[:] = rest
                if line.strip() == SHOW_COMMAND:
                    self.show_requested.emit()
            if len(buffer) > MAX_BUFFER_BYTES:
                buffer.clear()

        socket.readyRead.connect(on_ready)
        socket.disconnected.connect(socket.deleteLater)
        if socket.bytesAvailable():
            on_ready()


def exit_second_instance() -> None:
    """Тихий выход повторного экземпляра после рукопожатия."""
    sys.exit(0)