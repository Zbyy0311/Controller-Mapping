"""JSON-lines service used by the Electron child process."""

from __future__ import annotations

import asyncio
import base64
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
from io import BytesIO
import json
import logging
import math
import os
import sys
from threading import Event, RLock, Thread, current_thread
import time
from typing import Any, Callable, TextIO

from controller_mapper.backends import DryRunBackend
from controller_mapper.model import ControllerState, Profile
from controller_mapper.runtime import RuntimeStatus, run_mapping
from controller_mapper.xinput import XInputReader, emergency_pressed


_VERSION = "0.5.19"
_LOG = logging.getLogger(__name__)


class _RpcError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class _Session:
    profile: Profile
    reader: Any
    mode: str
    udid: str | None
    stop: Event
    latest_input: ControllerState | None = None
    controller: int = 0
    loop: asyncio.AbstractEventLoop | None = None
    task: asyncio.Task | None = None
    entered_mapping: bool = False
    release_succeeded: bool | None = None
    reset_touches: Event | None = None
    on_input_edge: Callable[[dict[str, Any]], None] | None = None
    stick_settle_ms: float = 0.0
    last_performance_log: float = 0.0


class _TrackingReader:
    def __init__(self, session: _Session) -> None:
        self._session = session

    def read(self) -> ControllerState:
        state = self._session.reader.read()
        if not isinstance(state, ControllerState):
            raise TypeError("controller reader did not return ControllerState")
        previous = self._session.latest_input
        self._session.latest_input = state
        if previous is not None and self._session.on_input_edge:
            pressed = sorted(state.buttons - previous.buttons)
            if pressed:
                self._session.on_input_edge({"at_ms": time.time_ns() / 1_000_000, "pressed": pressed, "mode": self._session.mode})
        return state


class Service:
    """Synchronous RPC facade with an isolated background mapping worker."""

    def __init__(
        self,
        *,
        notify: Callable[[dict[str, Any]], None] | None = None,
        reader_factory: Callable[[int], Any] | None = None,
        simulated_backend_factory: Callable[[], Any] | None = None,
        live_backend_factory: Callable[[str], Any] | None = None,
        doctor_factory: Callable[[], Any] | None = None,
        capture_bytes_factory: Callable[[str], Any] | None = None,
        worker_join_timeout: float = 4.0,
        capture_timeout: float = 30.0,
        usb_broker_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._notify_callback = notify
        self._reader_factory = reader_factory or XInputReader
        self._simulated_backend_factory = simulated_backend_factory or DryRunBackend
        self._live_backend_factory = live_backend_factory or self._shared_usb_backend
        self._usb_broker_factory = usb_broker_factory
        self._usb_broker = None
        self._doctor_factory = doctor_factory
        self._capture_bytes_factory = capture_bytes_factory
        self._worker_join_timeout = worker_join_timeout
        self._capture_timeout = capture_timeout

        self._lock = RLock()
        self._phase = "idle"
        self._mode: str | None = None
        self._session: _Session | None = None
        self._thread: Thread | None = None
        self._last_status: dict[str, Any] | None = None
        self._last_error: dict[str, str] | None = None
        self._last_release_succeeded: bool | None = None

    def set_notifier(self, notify: Callable[[dict[str, Any]], None] | None) -> None:
        """Replace the event sink, used by the stdio server to serialize writes."""
        self._notify_callback = notify

    def handle(self, request: Any) -> dict[str, Any]:
        """Handle one decoded request and return its response envelope."""
        request_id = request.get("id") if isinstance(request, dict) else None
        try:
            if not isinstance(request, dict):
                raise _RpcError("invalid_request", "request must be a JSON object")
            if not (isinstance(request_id, (str, int)) and not isinstance(request_id, bool)):
                raise _RpcError("invalid_request", "id must be a string or integer")
            extra = set(request) - {"id", "method", "params"}
            if extra:
                raise _RpcError("invalid_request", f"unknown request fields: {', '.join(sorted(extra))}")
            method = request.get("method")
            if not isinstance(method, str) or not method:
                raise _RpcError("invalid_request", "method must be a non-empty string")
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise _RpcError("invalid_params", "params must be an object")
            result = self._dispatch(method, params)
            return {"id": request_id, "result": result}
        except _RpcError as exc:
            return {"id": request_id, "error": {"message": str(exc), "code": exc.code}}
        except Exception as exc:
            _LOG.exception("RPC method failed")
            return {
                "id": request_id,
                "error": {"message": f"{type(exc).__name__}: {exc}", "code": "internal_error"},
            }

    def close(self) -> dict[str, Any]:
        """Stop a running session, as used on stdin EOF and process shutdown."""
        status = self._stop()
        if not status["running"] and self._usb_broker is not None:
            self._usb_broker.close()
            self._usb_broker = None
        return status

    def _usb(self):
        with self._lock:
            if self._usb_broker is None:
                from controller_mapper.usb_broker import UsbSessionBroker
                self._usb_broker = (self._usb_broker_factory or UsbSessionBroker)()
            return self._usb_broker

    def _shared_usb_backend(self, udid):
        return self._usb().touch_backend(udid)

    def _dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "ping":
            self._check_fields(params, set())
            return {"version": _VERSION, "pid": os.getpid()}
        if method == "detect":
            self._check_fields(params, set())
            doctor = self._doctor_factory
            if doctor is None:
                from controller_mapper.cli import doctor as doctor
            return asyncio.run(doctor())
        if method == "validate_profile":
            self._check_fields(params, {"profile"}, {"profile"})
            try:
                return Profile.from_dict(params["profile"]).to_dict()
            except (TypeError, ValueError) as exc:
                raise _RpcError("invalid_profile", str(exc)) from exc
        if method == "controller_state":
            self._check_fields(params, {"controller"})
            controller = self._controller_index(params.get("controller", 0))
            state = self._read_controller(controller)
            return _controller_to_dict(state)
        if method == "start":
            self._check_fields(
                params,
                {"profile", "controller", "mode", "udid", "calibrated", "stick_settle_ms"},
                {"profile", "mode"},
            )
            return self._start(params)
        if method == "stop":
            self._check_fields(params, set())
            return self._stop()
        if method == "reset_touches":
            self._check_fields(params, set())
            with self._lock:
                if self._session is None or self._phase != "running":
                    raise _RpcError("not_running", "没有正在运行的映射会话")
                self._session.reset_touches.set()
            return {"requested": True}
        if method == "status":
            self._check_fields(params, set())
            return self._status()
        if method == "usb_mirror_start":
            self._check_fields(params, {"udid", "quality"}, {"udid"})
            udid, quality = params["udid"], params.get("quality", "sharp")
            if not isinstance(udid, str) or not udid.strip() or len(udid) > 256:
                raise _RpcError("invalid_params", "USB 投屏必须选择已连接 iPad 的 UDID")
            if quality not in ("sharp", "balanced", "native"):
                raise _RpcError("invalid_params", "USB 投屏画质必须是 sharp、balanced 或 native")
            with self._lock:
                session = self._session
                if session is not None and session.mode == "live" and session.udid != udid.strip():
                    raise _RpcError("device_conflict", "USB 视频与映射必须使用同一台 iPad")
            return self._usb().start_video(udid.strip(), quality)
        if method == "usb_mirror_stop":
            self._check_fields(params, set())
            return self._usb().stop_video()
        if method == "usb_mirror_status":
            self._check_fields(params, set())
            return self._usb().get_status()
        if method == "capture":
            self._check_fields(params, {"udid"}, {"udid"})
            return self._capture(params["udid"])
        if method == "shutdown":
            self._check_fields(params, set())
            return self._stop()
        raise _RpcError("method_not_found", f"unknown method: {method}")

    @staticmethod
    def _check_fields(
        params: dict[str, Any], allowed: set[str], required: set[str] | None = None
    ) -> None:
        missing = (required or set()) - set(params)
        extra = set(params) - allowed
        if missing:
            raise _RpcError("invalid_params", f"missing params: {', '.join(sorted(missing))}")
        if extra:
            raise _RpcError("invalid_params", f"unknown params: {', '.join(sorted(extra))}")

    @staticmethod
    def _controller_index(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3:
            raise _RpcError("invalid_params", "controller must be an integer from 0 to 3")
        return value

    def _read_controller(self, controller: int) -> ControllerState:
        # The input monitor can refresh independently of the slower status events.
        # Reuse the worker's sample rather than compete with it for XInput reads.
        with self._lock:
            session = self._session
            if self._phase == "running" and session is not None and session.controller == controller and session.latest_input is not None:
                return session.latest_input
        try:
            reader = self._reader_factory(controller)
            state = reader.read()
            if not isinstance(state, ControllerState):
                raise TypeError("controller reader did not return ControllerState")
            return state
        except _RpcError:
            raise
        except Exception as exc:
            raise _RpcError(
                "controller_unavailable", f"unable to read controller {controller}: {exc}"
            ) from exc

    def _start(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._phase != "idle" or (self._thread is not None and self._thread.is_alive()):
                raise _RpcError("already_running", "a mapping session is already running or stopping")

        mode = params["mode"]
        if mode not in ("simulate", "live"):
            raise _RpcError("invalid_params", "mode must be 'simulate' or 'live'")
        try:
            profile = Profile.from_dict(params["profile"])
        except (TypeError, ValueError) as exc:
            raise _RpcError("invalid_profile", str(exc)) from exc
        controller = self._controller_index(params.get("controller", 0))
        stick_settle_ms = params.get("stick_settle_ms", 0.0)
        if isinstance(stick_settle_ms, bool) or not isinstance(stick_settle_ms, (int, float)) or not math.isfinite(stick_settle_ms) or not 0 <= stick_settle_ms <= 100:
            raise _RpcError("invalid_params", "stick_settle_ms must be between 0 and 100")
        udid: str | None = None
        if mode == "live":
            candidate = params.get("udid")
            if not isinstance(candidate, str) or not candidate.strip():
                raise _RpcError("live_confirmation_required", "live mode requires a non-empty udid")
            if params.get("calibrated") is not True:
                raise _RpcError("live_confirmation_required", "live mode requires calibrated=true")
            udid = candidate.strip()

        try:
            reader = self._reader_factory(controller)
        except Exception as exc:
            raise _RpcError(
                "controller_unavailable", f"unable to open controller {controller}: {exc}"
            ) from exc
        try:
            initial_state = reader.read()
        except Exception as exc:
            raise _RpcError(
                "controller_unavailable", f"unable to read controller {controller}: {exc}"
            ) from exc
        if not isinstance(initial_state, ControllerState):
            raise _RpcError("controller_unavailable", "controller reader returned an invalid state")
        if not initial_state.connected:
            raise _RpcError(
                "controller_not_connected",
                f"controller {controller} is not connected; mapping was not started",
            )

        session = _Session(profile, reader, mode, udid, Event(), latest_input=initial_state, controller=controller)
        session.reset_touches = Event()
        session.stick_settle_ms = float(stick_settle_ms)
        session.on_input_edge = lambda data: self._emit({"event": "input-edge", "data": data})
        with self._lock:
            if self._phase != "idle" or (self._thread is not None and self._thread.is_alive()):
                raise _RpcError("already_running", "a mapping session is already running or stopping")
            self._session = session
            self._phase = "connecting" if mode == "live" else "running"
            self._mode = mode
            self._last_status = None
            self._last_error = None
            self._last_release_succeeded = None
            worker = Thread(target=self._worker, args=(session,), name="controller-mapping", daemon=False)
            self._thread = worker
            worker.start()
        return self._status()

    def _worker(self, session: _Session) -> None:
        error: dict[str, str] | None = None
        try:
            asyncio.run(self._run_session(session))
        except _SessionReportedError as exc:
            error = exc.error
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError) and session.stop.is_set():
                pass
            else:
                _LOG.exception("Mapping worker failed", exc_info=exc)
                code = "release_failed" if session.release_succeeded is False else "mapping_error"
                error = {"message": f"{type(exc).__name__}: {exc}", "code": code}
                with self._lock:
                    self._last_error = error
                self._emit({
                    "event": "error",
                    "data": {**error, "releaseSucceeded": session.release_succeeded},
                })
        finally:
            if session.entered_mapping and session.release_succeeded is None and error is None:
                session.release_succeeded = True
            with self._lock:
                self._last_release_succeeded = session.release_succeeded
                if self._session is session:
                    self._session = None
                    self._phase = "idle"
                    self._mode = None
                    self._last_error = error
            event_data: dict[str, Any] = {
                "running": False,
                "phase": "idle",
                "mode": session.mode,
                "releaseSucceeded": session.release_succeeded,
            }
            if error is not None:
                event_data["error"] = error
            self._emit({"event": "state", "data": event_data})

    async def _run_session(self, session: _Session) -> None:
        session.loop = asyncio.get_running_loop()
        session.task = asyncio.current_task()
        with self._lock:
            if self._session is not session or session.stop.is_set():
                return
            if session.mode == "simulate":
                self._phase = "running"
        try:
            if session.mode == "simulate":
                backend = self._simulated_backend_factory()
                with self._lock:
                    if session.stop.is_set():
                        return
                    self._phase = "running"
                session.entered_mapping = True
                await run_mapping(
                    session.profile,
                    _TrackingReader(session),
                    backend,
                    session.stop,
                    lambda status: self._on_runtime_status(session, status),
                    emergency=emergency_pressed,
                    reset_touches=session.reset_touches,
                    stick_settle_ms=session.stick_settle_ms,
                )
                session.release_succeeded = True
                return

            async with self._live_backend_factory(session.udid) as backend:
                with self._lock:
                    if session.stop.is_set():
                        return
                    self._phase = "running"
                session.entered_mapping = True
                await run_mapping(
                    session.profile,
                    _TrackingReader(session),
                    backend,
                    session.stop,
                    lambda status: self._on_runtime_status(session, status),
                    emergency=emergency_pressed,
                    reset_touches=session.reset_touches,
                    stick_settle_ms=session.stick_settle_ms,
                )
                session.release_succeeded = True
        except asyncio.CancelledError:
            if not session.stop.is_set():
                session.release_succeeded = session.entered_mapping
                raise
        except Exception as exc:
            if session.entered_mapping:
                release_failed = "释放触点失败" in str(exc)
                session.release_succeeded = not release_failed
            code = "release_failed" if session.release_succeeded is False else "mapping_error"
            _LOG.exception("Mapping session ended with an error")
            error = {"message": f"{type(exc).__name__}: {exc}", "code": code}
            with self._lock:
                self._last_error = error
            self._emit({
                "event": "error",
                "data": {
                    **error,
                    "releaseSucceeded": session.release_succeeded,
                },
            })
            # The worker's final state event carries the same error.
            raise _SessionReportedError(error)

    def _on_runtime_status(self, session: _Session, status: RuntimeStatus) -> None:
        input_state = session.latest_input
        with self._lock:
            phase = self._phase if self._phase == "stopping" else "running"
        data = {
            "running": True,
            "phase": phase,
            "mode": session.mode,
            "connected": status.connected,
            "active": [asdict(contact) for contact in status.active],
            "dropped": list(status.dropped),
            "frames": status.frames,
            "send_ms": status.send_ms,
            "interval_ms": status.interval_ms,
            "latency": status.latency,
            "message": status.message,
            "input": _controller_to_dict(input_state) if input_state is not None else None,
        }
        with self._lock:
            self._last_status = data
        now = time.monotonic()
        if session.mode == "live" and now - session.last_performance_log >= 1.0:
            session.last_performance_log = now
            video = self._usb_broker.get_status() if self._usb_broker is not None else {}
            pipeline = video.get("pipeline") or {}

            def stage_p95(name):
                return (pipeline.get(name) or {}).get("p95")

            # Only bounded counters/timings: no USB payloads, credentials or
            # controller coordinates. These measure host submission, not game
            # response or the iPad's accepted touch rate.
            _LOG.info("mapping_performance %s", json.dumps({
                "frames": status.frames, "poll_hz": session.profile.poll_hz,
                "latency": status.latency,
                "video": {
                    **{key: video.get(key) for key in
                       ("quality", "phase", "fps", "receivedFrames", "frameAgeMs")},
                    "pipeline": {
                        "receive_hz": pipeline.get("receive_hz"),
                        "decode_hz": pipeline.get("decode_hz"),
                        "queue_p95": stage_p95("queue_ms"),
                        "decode_p95": stage_p95("decode_ms"),
                        "reformat_p95": stage_p95("reformat_ms"),
                        "copy_p95": stage_p95("copy_ms"),
                        "total_p95": stage_p95("total_ms"),
                        "decode_errors": pipeline.get("decode_errors"),
                        "hwaccel": pipeline.get("hwaccel"),
                        "rtp": pipeline.get("rtp"),
                    },
                },
                "scope": "host_submission_not_device_latency",
            }, ensure_ascii=False, separators=(",", ":")))
        self._emit({"event": "status", "data": data})

    def _status(self) -> dict[str, Any]:
        with self._lock:
            worker_alive = self._thread is not None and self._thread.is_alive()
            session = self._session
            phase = self._phase
            if phase == "idle" and worker_alive:
                phase = "stopping"
            result: dict[str, Any] = {
                "running": phase != "idle" or session is not None or worker_alive,
                "phase": phase,
                "mode": self._mode,
                "releaseSucceeded": (
                    session.release_succeeded if session is not None else self._last_release_succeeded
                ),
            }
            if self._last_status is not None:
                result["lastStatus"] = dict(self._last_status)
            if self._last_error is not None:
                result["error"] = dict(self._last_error)
            return result

    def _stop(self) -> dict[str, Any]:
        with self._lock:
            session = self._session
            worker = self._thread
            if worker is None or not worker.is_alive():
                return self._status()
            previous_phase = self._phase if session is not None else "idle"
            if session is not None:
                session.stop.set()
                self._phase = "stopping"
                loop, task = session.loop, session.task
            else:
                loop, task = None, None

        # A connecting session must be cancelled; a running session exits through
        # run_mapping's finally block so it can send its best-effort release frame.
        if session is not None and previous_phase == "connecting" and loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        if worker is not current_thread():
            worker.join(timeout=self._worker_join_timeout)
        return self._status()

    def _capture(self, udid_value: Any) -> dict[str, Any]:
        if not isinstance(udid_value, str) or not udid_value.strip():
            raise _RpcError("invalid_params", "capture requires a non-empty udid")
        udid = udid_value.strip()
        capture = self._capture_bytes_factory or _capture_screenshot_bytes
        try:
            shared_udid = getattr(self._usb_broker, "udid", None)
            if self._capture_bytes_factory is None and shared_udid is not None:
                if udid != shared_udid:
                    raise RuntimeError("USB 投屏或映射运行时，只能读取同一台 iPad 的画面。")
                raw = self._usb_broker.capture_frame(udid)
            else:
                raw = asyncio.run(asyncio.wait_for(capture(udid), timeout=self._capture_timeout))
        except asyncio.TimeoutError as exc:
            raise _RpcError("capture_timeout", "screenshot capture timed out") from exc
        except Exception as exc:
            raise _RpcError("capture_failed", f"screenshot capture failed: {type(exc).__name__}: {exc}") from exc
        try:
            from PIL import Image

            with Image.open(BytesIO(raw)) as image:
                image.load()
                width, height = image.size
                converted = image.convert("RGBA")
                output = BytesIO()
                converted.save(output, format="PNG")
                png = output.getvalue()
        except Exception as exc:
            raise _RpcError("capture_failed", f"screenshot data is not a readable image: {exc}") from exc
        return {
            "dataUrl": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
            "width": width,
            "height": height,
        }

    def _emit(self, notification: dict[str, Any]) -> None:
        callback = self._notify_callback
        if callback is None:
            return
        try:
            callback(notification)
        except Exception:
            _LOG.exception("Unable to write notification")


class _SessionReportedError(Exception):
    def __init__(self, error: dict[str, str]) -> None:
        super().__init__(error["message"])
        self.error = error


async def _capture_screenshot_bytes(udid: str) -> bytes:
    from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot

    async with PreferredRsdTunnel(serial=udid, autopair=False) as rsd:
        async with DvtProvider(rsd) as dvt, Screenshot(dvt) as screenshot:
            return await screenshot.get_screenshot()


def _controller_to_dict(state: ControllerState) -> dict[str, Any]:
    return {
        "buttons": sorted(state.buttons),
        "lx": state.lx,
        "ly": state.ly,
        "rx": state.rx,
        "ry": state.ry,
        "lt": state.lt,
        "rt": state.rt,
        "connected": state.connected,
    }


def _reject_constant(value: str) -> None:
    raise ValueError(f"invalid JSON numeric constant: {value}")


def _json_line(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def serve(stdin: TextIO | None = None, stdout: TextIO | None = None, service: Service | None = None) -> int:
    """Read and write one JSON object per line until shutdown or EOF."""
    source = stdin or sys.stdin
    sink = stdout or sys.stdout
    write_lock = RLock()

    def write(value: dict[str, Any]) -> None:
        with write_lock:
            sink.write(_json_line(value) + "\n")
            sink.flush()

    rpc_service = service or Service()
    rpc_service.set_notifier(write)

    def handle_background(request: Any) -> None:
        try:
            write(rpc_service.handle(request))
        except Exception:
            _LOG.exception("Unable to complete background RPC request")

    try:
        while True:
            line = source.readline()
            if line == "":
                break
            try:
                request = json.loads(line, parse_constant=_reject_constant)
            except (json.JSONDecodeError, ValueError) as exc:
                write({"id": None, "error": {"message": f"invalid JSON: {exc}", "code": "parse_error"}})
                continue
            if isinstance(request, dict) and request.get("method") in {"capture", "detect", "usb_mirror_start", "usb_mirror_stop"}:
                # These read-only operations may wait on a device. Keep parsing
                # stdin so a following stop or shutdown request is not delayed.
                Thread(
                    target=handle_background,
                    args=(request,),
                    name="controller-rpc-readonly",
                    daemon=True,
                ).start()
                continue
            response = rpc_service.handle(request)
            write(response)
            if isinstance(request, dict) and request.get("method") == "shutdown":
                break
    finally:
        rpc_service.close()
    return 0


def main() -> int:
    # A pipe inherits the Windows locale unless configured explicitly. Electron
    # sends UTF-8 JSON, including user profile names and Chinese status text.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    if sys.argv[1:2] == ["--native-usb-worker"]:
        from controller_mapper.native_usb_worker import main as native_main
        return native_main(sys.argv[2:])
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    protocol_stdout = sys.stdout
    with redirect_stdout(sys.stderr):
        return serve(stdout=protocol_stdout)


if __name__ == "__main__":
    raise SystemExit(main())
