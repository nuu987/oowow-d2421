# oowow-d2421

为 **Anker Nebula Capsule II（`D2421/DM8261` Amlogic S905X `gxl_p212_2g`）** 所定制移植的 Khadas oowow 救援恢复用的 U 盘启动系统。  
  
> 基于官方 `vim1-oowow-260522.000-sd.img.gz`

欢迎来自 CoreELEC、Armbian 等第三方系统的社区维护人员与技术玩家扩展支援此设备，本人精力有限

## 安全警告

- Nebular Capsule II 启用了 Amlogic 安全启动（所谓的**高安版**），且无解锁 Bootloader 渠道与方法，含有 AVB 校验 6 个主要分区，因此本移植仅聚焦备份（此为谷歌方面的强制设备认证才能正常使用 Netflix/Disney/Amazon 等应用）
- 本移植版已对所有 VIM1 专属功能及高危擦除/刷写菜单（含 3 项 eMMC 擦除、U-Boot 更新、SPI/KBI/MCU 刷写等）实施了**菜单精简 + 底层脚本拦截**，仅保留本地 eMMC 备份与本地备份还原，**但未测试还原功能。**

## 主要特性与功能

- 修正 DLPC3435 光机物理过扫描导致的边缘与顶栏裁切，将画面整体向下移动避免最上方的文字被横向裁剪掉一半
- 适配原版红外遥控器操作导航，但是遥控器打不了字，建议用 USBHUB 接键盘或连接 WiFi 在网页端的控制中心操作
- 新增并默认开启 Easy WiFi 功能，在配置文件中填写 WiFi 名与密码即可在启动时自动连接 WiFi
- 保留使用 USBHUB 有线联网功能，**但未实测**
- 适配并修正原版 oowow 的分区读取问题，使用 Amlogic 专有分区格式读取并修正超 4G 分区的读取问题
- 自动建立 dumps 分区并开启实时日志记录至 dumps 分区
- 默认关闭防火墙避免给自己挖坑

## 用法

### 1. 烧录镜像到 U 盘

1. 下载最新 Releases
2. 使用 [balenaEtcher](https://etcher.balena.io/) 或 `dd` 将镜像写入 U 盘。
> **兼容性提示**：实测部分老 U 盘在冷启动时枚举较慢会被原厂 U-Boot 超时跳过而回落启动至原厂 Recovery。若遇到此情况，需要使用外接 USBHub 或更换枚举较快的 USB 3.0 读卡器/U 盘。

### 2. （可选）预设自动连入的 Wi-Fi

写入完成后打开 U 盘的 `rescue` 分区并编辑 **`rescue/config/easy_wifi.txt`**：
```
ENABLED=1
SSID=oowow
PASS=12345678
```
- `ENABLED=1`：自动开启 Easy Wi-Fi 并连接预设网络（默认 `oowow` / `12345678`）。`ENABLED=0` 则开机默认不自动开启；但运行中手动开启 Easy Wi-Fi 时，仍会尝试连接此处预设的 Wi-Fi
- 留空 `PASS=` 可连接无密码开放 Wi-Fi，理论上修正了并允许输入特殊字符与中文，**但未实测**

### 3. 从 U 盘引导启动
- **方式 A**：插入 U 盘，并长按机身电源键开机，**当机身顶部的按钮灯光亮起立即快速连按遥控器的 `HOME` 键**（**切勿长按**）即可触发 Amlogic 的更新启动流程并启动 U 盘中的 oowow。
- **方式 B**：在 Android 系统中通过任意终端应用执行 `adb reboot update` 即可，推荐使用 `adb` 执行

首次启动后，OOWOW 会自动将 U 盘剩余空间格式化为 exFAT `dumps` 分区用于存放 eMMC 镜像备份与 `Logs/` 实时日志。

## 构建
> 仅由 Gemini 4 Neon 编写与构建测试，不推荐实际使用
 
本仓库仅包含补丁与构建脚本，需从 [Khadas](https://dl.khadas.com/products/oowow/system/versions/vim1/) 获取 `vim1-oowow-260522.000-sd.img.gz`。

```bash
# 1. 构建并校验
python scripts/build_image.py \
  --base /path/to/vim1-oowow-260522.000-sd.img.gz \
  --overlay ./overlay \
  --output ./nebula-capsule2-d2421-oowow-260522-v12-usb.img.gz
```

## 已知问题

- Type-C 接口仅充电，无数据传输功能
- 原厂 Recovery 的 Power off 实际为重启，oowow 也一样，暂未解决对齐 MCU 关机指令（欢迎 PR 解决）
- [HDMI DDC 强制启动](https://docs.u-boot.org/en/v2026.04/board/amlogic/boot-flow.html)（又名晶晨短接刷机神器）对此设备无效，此设备的 HDMI 为**输入口**。已使用可成功强制其他设备从 USB 启动的 Pico Pi 运行的 MicroPython 程序在此设备上实测无效。

## 致谢

- [Khadas oowow](https://dl.khadas.com/products/oowow/)
- Google 4 Neon + Carbon

## LICENSE
GNU GPLv3
