Overview
========
This is a simple control interface for the NanoVNA.  An HTML interface is provided 
that allows the user to perform VSWR sweeps of antennas or other devices.  Calibration is also possible using the interface.

Why an HTML interface?  Among other reasons, this makes the NanoVNA compatible with screen reader technology.

This program was designed by N1FMV and KC1FSZ.

Precise Installation Instructions (Windows)
===========================================

* Download nanovna-controller-vN-windows-x64.zip (where N is the version) from the release area: https://github.com/HegrJan/nanovna-controller/releases
* Optionally verify the download against the SHA-256 checksum shown next to the zip on the release page.  In PowerShell:

            (Get-FileHash .\nanovna-controller-vN-windows-x64.zip -Algorithm SHA256).Hash

* Unzip the file into your PC somewhere.  A good place is C:\nano.  This will create a 
base folder that contains the .exe, the config.ini file, and a static folder.  You 
should get something that looks like this:

![Install](docs/dm0.jpg)

* Add your base folder to the Windows PATH.  For example:

            set PATH=c:\nano;%PATH%

* Edit the config.ini file in the base folder using a text editor (like Notepad).
  - Set the workdir to a location where you'd like to store working files created by the controller (i.e., user config files)
  - Set the TCP port you want to listen on for HTTP connections.
* Plug your NanoVNA into a USB port on your machine. Use the Windows Device Manager to 
determine which COM port number was assigned to your NanoVNA. This can be found by
expanding the "Ports (COM & LPT)" option on the Device Manager. In this example,
my NanoVNA was assigned to COM3:

![Device Manager Example](docs/dm1.jpg)

If you have multiple devices listed and you're having trouble determining which
one is the NanoVNA, unplug the NanoVNA and see which entry is removed from the list.
* Open a command prompt.
* Run the nanovna-controller.exe passing an argument of the base folder.  For example:

            nanovna-controller c:\nano

* Point your browser to http://localhost:8081.  Or use whatever port number you have configured in the config.ini file.
* Use the Administration tab to configure the serial port where the NanoVNA is connected.
Make sure this matches the COM port number that you determined above.
* Use the Status tab to check that your NanoVNA is connected. Press the "Refresh Status"
button and validate that the NanoVNA voltage and firmware versions are reported properly.
A good connection should look like this:

![Status Tab](docs/dm2.jpg)

Precise Installation Instructions (LINUX)
=========================================

Follow these instructions the first time you are installing/running the controller:

* Make sure you have a Git client installed.
* Make sure you have Python 3.7.3 or greater installed.
* Clone the Github repo and change into the project directory:

      git clone https://github.com/HegrJan/nanovna-controller.git
      cd nanovna-controller
* The location of your repo is called the base directory. 
* Setup a Python virtual environment (called dev in this case):

      python3 -m venv dev
* Activate the virtual environment by sourcing the activate script:

      . dev/bin/activate
* Install the required Python packages:

      pip install -r requirements.txt
* Edit the config.ini file in your base directory:
  - Set the work directory to a location where you'd like to store working files created by the controller (i.e., user config files)
  - Set the TCP port you want to listen on for HTTP connections.
* Launch the server by running main.py.  Pass the location of your base directory, which is most likely the current directory: 

      python main.py .
* Point your browser to http://localhost:8081.  Or use whatever port number you have configured in the config.ini file.
* Use the Administration tab to configure the serial port where the NanoVNA is connected.  On Linux this would typically be something like /dev/ttyACM0.
* Use the Status tab to validate that the NanoVNA is connected and responding to commands.

Once everything is installed the first time you can run it using these commands:

      cd nanovna-controller
      . venv/bin/activate
      python main.py .

NanoVNA Technical Information
============================
The data command causes the NanoVNA to return a list of reflection coefficients in real/imaginary pairs.  Each line contains one coefficient and the real/imaginary parts are space-delimited.

Gamma is the magnitude of the complex reflect coefficient.

VSWR = (1+Gamma)/(1-Gamma)

One Time Setup For Development
==============================
On Windows:

      python -m venv dev
      dev\Scripts\activate.bat
      python -m pip install --upgrade pip
      pip install -r requirements-windows.txt

Running (Development Mode)
==========================
Windows, command-line, development:

      python main.py

Building Requirements
=====================
* pyserial - For serial communications to the NanoVNA
* Flask - Needed for web serving
* numpy

PyInstaller Packaging
=====================

Releases are built by the GitHub Actions workflow in .github/workflows/release.yml.
Pushing a version tag (e.g. v6, matching VERSION in main.py) builds the .exe, packages it
with config.ini and the static folder into a zip, and creates a draft release with the zip.
To build locally instead:

* pip install PyInstaller
* pyinstaller --onefile main.py --name nanovna-controller

The .exe will end up in /dist
Zip the .exe, config.ini, and the static folder together.

Resolving Issues with PyInstaller Virus Detection
-------------------------------------------------
Many anti-malware tools have a problem with the pre-built bootloader
shipped in the standard PyInstaller distribution.  The work-around 
is to pull the source distribution of PyInstaller and build the 
bootloader locally.

* git clone https://github.com/pyinstaller/pyinstaller.git
* cd pyinstaller
* cd bootloader
* python ./waf all
* Switch to the nanovna-controller virtual environment
* pip install c:/Users/bruce/git/pyinstaller

Links
=====
* Prototype UI: https://brucemack.github.io/nanovna 
* NanoVNA command reference: https://4ham.ru/wp-content/uploads/2020/05/NanoVNA_Console_Commands_Dec-9-19-1.pdf

Removing the Cable from Antenna Measurements
============================================
When the NanoVNA is calibrated at its own port, a sweep shows the antenna as seen through the cable.
The cable turns the impedance and its loss makes the VSWR look better than it is. The Cable Removal panel
measures the cable once and saves it; the sweep panels can then remove it (Remove Cable list) and show the
values at the antenna.

* Far end open or shorted (accurate): disconnect the antenna, leave the end open or short it, and measure up to
  a frequency a little above the ones you will use. The impedance, delay and loss are all measured, so neither the
  velocity factor nor the length matters. The cable type only gives the shown length and a check of the loss.
* Antenna attached (approximate): for a cable whose end can't be reached. Enter the cable type and its length
  (within about 5 %), and use a calibration from about 0.05 MHz to 300 MHz. The impedance and delay are measured;
  the loss comes from the cable type, because a sweep can't tell it apart from power taken by the antenna.
  * Capacitance at the feed point, e.g. of a transformer, looks like a slightly longer cable. The VSWR is hardly
    affected, but the real and imaginary part of the impedance are less certain, especially at higher frequencies.
  * The antenna must reflect something. Don't use this method with a dummy load: its weak reflection doesn't show
    the cable end reliably.

Results include the uncertainty that follows from that of the cable, the calibration and the connectors. Calibrating
at the far end of the cable, if possible, is still the most accurate way. Currents on the outside of the cable, which
make it a part of the antenna, can't be removed: if the resonance moves when you move or touch the cable, the values
depend on the cable and will change with another one. Measuring a cable again under the same name replaces it.

Change Notes
============

Version 10
----------
* New Cable Removal panel: measures the cable between the NanoVNA and the antenna, with its far end open or shorted, or approximately with the antenna attached, and saves it under a name.
* The Sweep and Complex Sweep panels have a new Remove Cable list. With a saved cable selected, all results are those at the antenna end of the cable, with the uncertainty of the VSWR and impedance.
* NanoVNAs are detected by their USB ID, so the right serial port is chosen by default, and the NanoVNA is found again when it gets another port.
* The log file is written as UTF-8.
* A measured reflection larger than 1 (noise or an inaccurate calibration) no longer gives a negative VSWR marked as the best match; the VSWR is shown as ∞. It also affects the VSWR of the frequencies next to it much less, and a reflection of exactly 0 or 1 no longer stops the sweep.

Version 9
---------
* The Administration panel has an Apply button; settings are saved only when it is pressed.
* New Sweep Points setting (default 101, which works on all devices; many newer devices support 201, 401 or more).
* Calibration uses the Sweep Points setting too, so it has the same resolution as the measurements.
* New Cable TDR panel (time domain reflectometry) that locates the cable end, faults, bad connectors and impedance changes along a cable:
  * Enter the maximum cable length and frequency; a higher frequency gives a finer distance resolution. Calibrate from about 0.05 MHz up to the maximum frequency.
  * Lists each reflection with its distance, size and the impedance before and after it, and shows the approximate impedance along the cable.
  * Warns about measurements outside the calibrated range, an inaccurate calibration, a missing cable end, and probable repeat echoes.

Version 8
---------
* Cable Length results are now rated good, fair or low reliability, and the physical length shows a ± error estimate from phase noise (it doesn't include a wrong velocity factor, and it is hidden when reliability is low). A warning is also shown when the phase deviates noticeably from a straight line.

Version 7
---------
* New Cable Length panel that measures the length of a coax cable connected to the calibrated port, with its far end left open or shorted:
  * The length is computed from the slope of the S11 phase over the frequency range (a straight-line fit over all measured points), using the velocity factor of the selected cable type (common cables are listed, or a custom velocity factor can be entered).
  * Also shows the electrical length, the one-way delay, whether the far end looks open or shorted, and the approximate cable loss at the start, middle and end frequency.
  * The maximum measurable length depends on the frequency range (the default 1 to 30 MHz measures up to about 170 m of solid polyethylene cable); warnings are shown when the cable is close to that limit, too short for the range, or when the far end looks terminated.

Version 6
---------
* Sweep and complex sweep panels now show an analysis below the result table, computed from the full-resolution sweep data:
  * A list of local VSWR minima and maxima (small noise-level wiggles are ignored).
  * The frequency ranges where the VSWR is at or below one or more thresholds (new "VSWR Thresholds" field, default "1.2, 1.5"), including the best VSWR within each range.
* Measurements use the NanoVNA's `scan` command when the firmware supports it (fresh data, no fixed wait). Firmwares without a usable `scan` fall back to `sweep` followed by reading `frequencies`/`data`.
* The Status page also shows the device serial number and device info.
* Fixed the Status page failing when the firmware doesn't support the `vbat` command (battery voltage is shown as N/A).
* The Windows executable now finds config.ini and the static folder in its own folder, so the base folder argument is optional.
* Upgraded the bundled third-party libraries: jQuery 3.5.1 to 3.7.1 and Handlebars 4.7.6 to 4.7.8.

Version 5
---------
* Added series capacitance, series inductance, impedance magnitude, S11 phase, S11 return loss to the complex sweep panel

Version 4
---------
* If the user has not explicitly defined a serial port, we now default to use the first USB serial port found on the machine (but not COM1).  (Thanks to Chris VE3RWJ)
* Other logging cleanups to cut down on clutter
* Removed the numpy work-around since Windows 10 has cleaned up the fmod error.

Version 3
---------
* Major rework of calibration process.
* Cleaned up some of the noise on the console window at startup.
* Automatically stripping spaces from serial port entry on administration tab.
* If a single number is entered into the serial port box, automatically add the "com" prefix.
* Fixed problem with complex impedance.  Now showing real and imaginary components.
* Using locally-compiled PyInstaller bootloader to avoid issues with Windows Threat Detection.

Version 2
---------
* Defaults to COM6
* Able to auto-sense the base dir
* Error checks for config.ini and static dir
* Changing numpy version to address Windows bug

Version 1
---------
* Initial version

Screenshots
===========

Here are some pictures of what the HTML screens look like.  You might be thinking 
that the UI is not very impressive, but please keep in mind that 
one of the design objectives was to create an application that is easy to use
for visually-impaired operators.  The HTML has been structured 
using semantic mark-up and ARIA tags so that it can be integrated smoothly with 
the Microsoft Narrator screen reader.  I am new to this technology but I find it
quite interesting.  I would welcome comments from people with more experience in 
this area.

The sweep panel:

![Sweep Panel Picture](docs/s1.png)

The complex sweep panel:

![Complex Sweep Panel Picture](docs/cs1.png)

The administration panel:

![Administration Panel Picture](docs/ap1.png)

The status panel:

![Status Panel Picture](docs/sp.png)
