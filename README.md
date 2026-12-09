# oowow-d2421

English | [中文](README_cn.md)

Khadas OOWOW for **Nebula Capsule II (`D2421/DM8261` Amlogic S905X `gxl_p212_2g`)**.

> Based on the `vim1-oowow-260522.000-sd.img.gz`.  

Contributions from CoreELEC, Armbian, and other third-party community maintainers for this device are welcome.


## Warning

- Nebula Capsule II has **AVB verified boot** enabled and there is no way to unlock the bootloader. Because of that, currently, this port of khadas oowow is mainly for backup emmc. **(PR or contact  appreciated for installing a custom ROM or stock mod, you could ask for help from CoreELEC/Armbian etc.)**  
  > Note: This **DOES NOT** mean that you can't flash or write partition.

- All VIM1 only stuff and brick/erase/flash menus (including eMMC wipe options, U-Boot updates, SPI/KBI/MCU flashing) have been **removed from the menus AND blocked at the system level**. Only eMMC dumping and local backup restoring are available — **note that restore emmc backup hasn't been tested.**

## Enabled Features

- Fixes the display cropping caused by the DLPC3435 projector's physical overscan by shifting/scaling the display down into the visible area.
- Stock IR remote works out of the box for menu navigation. That said, a USB keyboard is required to type anything, or connect to Wi-Fi and use the web Control Center.
- Added a pre-configured Easy Wi-Fi feature (enabled by default): Enter your Wi-Fi SSID and password in the config file and it'll auto-connect on boot.
- USB Ethernet remain as untouched.
- Fixed reading eMMC partition using Amlogic MPT partition format instead by default, partition size overflow is fixed too.
- Automatically creates `dumps` partition on first boot and dumping logs at **real-time** in `dumps`.
- Firewall is disabled by default.

## Usage

### 1. Flashing
1. Download the latest Releases.
2. Flash using [balenaEtcher](https://etcher.balena.io/) or `dd` to the USB drive.
> **Compatibility Issue**: Some USB drives are too slow to power up, causing a timeout while enumerating USB in the early stage of boot; instead, it will boot into stock Recovery. If that happens, using a USB hub may help or try another one.

### 2. (Optional) Configure Easy Wi-Fi on startup
Edit **`rescue/config/easy_wifi.txt`** on your USB drive:
```
ENABLED=1
SSID=oowow
PASS=12345678
```
- `ENABLED=1`, Automatically turns on Easy Wi-Fi at boot and connects to the pre-configured WiFi SSID (defaults to `oowow` / `12345678`).  
  
  `ENABLED=0`, it stays off at boot, but the pre-configured WiFi SSID and password would still be saved for Easy Wi-Fi connection.
- `PASS=` with a blank for an open (no-password) Wi-Fi network. Special characters and Chinese/UTF-8 characters are supported, **but haven't been tested yet**.

### 3. Boot from USB
- **Method A**: Plug in the USB drive and hold the power button on the side of the projector to turn it on (2-3 seconds). **The moment the top button lights on, SPAM `HOME` button on remote** (**NOT HOLD**) before the NEBULA logo appears.
- **Method B**: Plug in the USB drive and run `reboot update` in `adb` or using any other terminal app to do that. doesn't require root.

On first boot, OOWOW will automatically format the remaining space on USB drive using exFAT for the `dumps` partition and logs.

## Building from Source  
> This is done & tested ONLY by Gemini 4 Neon.

Only patches and build scripts are available in the repo, you need to download the base image from [Khadas](https://dl.khadas.com/products/oowow/system/versions/vim1/): `vim1-oowow-260522.000-sd.img.gz` :  

```Bash
# Build the image and automatically run integrity + verification
python scripts/build_image.py \
  --base /path/to/vim1-oowow-260522.000-sd.img.gz \
  --overlay ./overlay \
  --output ./nebula-capsule2-d2421-oowow-260522-v12-usb.img.gz
```

## Known Issues

- USB-C is charging only; no data transfer.
- Reboot when power off in recovery and oowow. This hasn't been fixed from mcu.
- **HDMI DDC BOOT IS NOT SUPPORTED**. The HDMI port on this device is for INPUT Signal only, tested using Pico Pi with a working HDMI DDC USB boot program written in MicroPython on other working device.  

## Credits

- [Khadas oowow](https://dl.khadas.com/products/oowow/)
- Google 4 Neon + Carbon

## License

GNU GPLv3
