# Printing Results

Posse Score supports thermal receipt printers (USB ESC/POS and Bluetooth),
CUPS printers (USB, WiFi, network), and lpr-based network printers. All print
modes accept `summary` (overall standings + clean shooters), `full` (summary +
every stage), or `category` (standings grouped by category).

Printing commands are CLI commands; the web UI has a **Print** button on the
results pages that generates a print file you can preview/download/share
(`/print_results/<mode>`, `/download_print_file`, `/share_print_file`, and
`/bt_print/<mode>` for Bluetooth).

## 1. USB thermal receipt printer (ESC/POS)

```text
set_thermal_printer              auto-detect /dev/usb/lp0 etc. and save
set_thermal_printer /dev/usb/lp0 set explicitly
thermal_print                    summary to configured USB printer
thermal_print full               summary + all stages
thermal_print category           category standings
```
`usb_print` and `set_usb_printer` are aliases. Configuration is saved in
`.thermal_printer` next to the app. Requires a supported device node (Linux/
Termux USB access); on Android APK USB device access depends on the OS/permissions.

## 2. Bluetooth / serial thermal printer

```text
set_bt_printer /dev/rfcomm0 [9600|115200]   save device path and baud
bt_setup                                    interactive setup (pairs/tests)
bt_print [summary|full|category]            print to Bluetooth printer
test_bt_printer                             print a test page
```
- Linux: pair the printer, bind with `sudo rfcomm bind 0 XX:XX:XX:XX:XX:XX`,
  then use `/dev/rfcomm0`.
- Android/Termux: pair in Android Bluetooth settings, then set the device
  path (e.g. `/dev/rfcomm0` or USB serial `/dev/ttyUSB0`).
- Default baud is 9600; some printers use 115200. Config is saved in
  `.bt_printer`.
- The Bluetooth print server module (`bt_print_server.py`) is not bundled in
  the Android APK; on the APK use the web print file / share flow instead, or
  the OS print service.

## 3. CUPS printer (USB, WiFi, network)

```text
set_cups_printer                 list CUPS printers (lpstat -p) and select
set_cups_printer HP_LaserJet     select by name
cups_print [summary|full|category]
```
Requires CUPS configured on the machine (any printer CUPS knows about, USB or
network). Config saved in `.cups_printer`.

## 4. WiFi / network printer via lpr

```text
set_wifi_printer "HP LaserJet"   or  set_wifi_printer 192.168.1.100
test_wifi_printer                send a test page via lpr
print_results wifi               print results via lpr
```
Config saved in `.wifi_printer`. Uses the system `lpr` command if available;
otherwise the web print flow generates a printable file.

## 5. File output and sharing

- CLI: `print_results file` (or `print_results` default) writes
  `<Match_Name>-print.txt`; `print_and_open [mode]` writes it and opens the
  system share menu (useful on Android/Termux).
- Web: **Results → Print** opens the print preview page with buttons for
  Summary/Full/Category, Download File, Share to Print App, and (where the
  Bluetooth module is available) direct Bluetooth print. The downloaded file
  can be opened in any print/file app.

## Troubleshooting

- **Printer not found**: check `ls /dev/usb/lp*` (USB), `lpstat -p` (CUPS),
  `ls /dev/rfcomm*` / `/dev/ttyUSB*` (Bluetooth/serial); re-run the matching
  `set_*` command.
- **Garbled thermal output**: wrong baud rate (`set_bt_printer /dev/rfcomm0 115200`)
  or printer not ESC/POS compatible.
- **CUPS prints nothing**: run `test_wifi_printer` or `echo test | lpr -P <name>`
  to verify the queue; check `lpstat -p` status.
- **Android APK**: use the web print preview/share flow; direct device nodes
  are limited by Android permissions.
