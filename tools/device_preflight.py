"""Read device/developer state without installing images or sending touches."""

import argparse
import asyncio
import contextlib
import json
from pathlib import Path

from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService


async def inspect_device(serial: str, check_rsd: bool) -> dict:
    result = {"touches_sent": 0, "device_suffix": serial[-6:]}
    async with await create_using_usbmux(serial=serial, autopair=False) as device:
        for key in ("DeviceClass", "ProductType", "ProductVersion", "BuildVersion", "HardwareModel"):
            result[key] = device.all_values.get(key)
        try:
            result["developer_mode"] = await device.get_developer_mode_status()
        except Exception as exc:
            result["developer_mode_error"] = f"{type(exc).__name__}: {exc}"
        try:
            async with MobileImageMounterService(device) as images:
                result["images"] = [
                    {k: v for k, v in image.items() if k in ("ImageType", "MountPath", "IsMounted")}
                    for image in await images.list_images()
                ]
        except Exception as exc:
            result["image_error"] = f"{type(exc).__name__}: {exc}"
    if check_rsd:
        if result.get("developer_mode") is False:
            result["rsd"] = "skipped: Developer Mode is disabled"
        else:
            try:
                async with contextlib.AsyncExitStack() as stack:
                    rsd = await asyncio.wait_for(
                        stack.enter_async_context(PreferredRsdTunnel(serial=serial, autopair=False)), 20,
                    )
                    names = rsd.peer_info.get("Services", {})
                    result["rsd"] = "connected"
                    result["hid_service_advertised"] = "com.apple.coredevice.hid.universalhidservice" in names
                    result["relevant_services"] = sorted(name for name in names if any(word in name.lower() for word in ("hid", "display", "screen")))
            except Exception as exc:
                result["rsd_error"] = f"{type(exc).__name__}: {exc}"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--udid", required=True)
    parser.add_argument("--rsd", action="store_true", help="also open a read-only developer tunnel")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = asyncio.run(asyncio.wait_for(inspect_device(args.udid, args.rsd), 35))
    except Exception as exc:
        result = {"touches_sent": 0, "error": f"{type(exc).__name__}: {exc}"}
    text = json.dumps(result, indent=2, ensure_ascii=False)
    print(text)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
