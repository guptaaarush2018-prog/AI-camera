# Setting up the Raspberry Pi

This is how the Pi 5, camera and Hailo-8L AI HAT were set up for this project. It follows
the RITS Summer AI Camp course material the project started from
([course folder](https://drive.google.com/drive/folders/16coOR8PlNzvmUm1vsaYJVF_bAOQGySa8)).
Once it's done, go back to the [README](../README.md) to install and run the code.

## Hardware

Connect the monitor (mini-HDMI), keyboard and mouse. Then fit the camera ribbon cable
into the CSI port: lift the connector tabs, insert the cable with its shiny contacts
facing away from the Ethernet port, and press the tabs down to lock it. Plug in the
USB-C power supply last.

## Camera

Log in, connect to Wi-Fi and update:

```bash
sudo apt update && sudo apt full-upgrade
```

The camera module is set by hand rather than auto-detected. In
`/boot/firmware/config.txt`, change `camera_auto_detect=1` to `camera_auto_detect=0`
and add `dtoverlay=imx708` under the `[all]` section, then reboot.

## Python tools

```bash
sudo apt install git v4l-utils python3-picamera2
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Reboot afterwards. The project's venv must be made with `--system-site-packages`,
because `picamera2`, `libcamera` and the Hailo bindings come from apt, not pip.

## Hailo NPU

Turn on PCIe Gen 3, which speeds up the link between the Pi and the NPU: run
`sudo raspi-config`, go to Advanced Options → PCIe Speed, choose Yes and reboot. Then
install the Hailo software and check that the NPU answers:

```bash
sudo apt install hailo-all
hailortcli fw-control identify
```

Reboot once more. The stock model the code uses by default is
`/usr/share/hailo-models/yolov8s_h8l.hef`, which `hailo-all` installs.

If the setup stops working after the Pi has sat idle, check those same pieces in order:
PCIe Gen 3 still on, `hailo-all` installed, `.venv` intact and the model file present.

## Still to measure on hardware

Nothing in the repo has been measured on the Pi yet. The first run against real
traffic should record answers to these, so the numbers in the docs can be checked:

1. Does detection run, and at what frame rate? The docs quote about 30 fps for
   yolov8s, but no measurement of it is recorded.
2. On real footage, which classes are detected reliably: car, truck, bus, motorcycle,
   bicycle, person?
3. Do the zone polygons drawn with `tools/draw_zones.py` line up with the lanes in the
   camera's view?
