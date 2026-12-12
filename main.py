"""
NanoVNA Controller
Designed by N1FMV and KC1FSZ
"""
import numpy as np
import nanovna as nv
from calcs import *
from flask import Flask, request, make_response, send_from_directory, send_file, jsonify, cli
import json
import logging
import configparser
import sys
import os
import util
import analysis
import cable
import tdr
import deembed
import math, cmath
import functools
import threading

def load_user_config():
    try:
        with open(static_config["workdir"] + "/userconfig.json") as f:
            return json.load(f)
    except Exception as ex:
        logging.warning("No user configuration setup yet")
        return {}


def save_user_config():
    with open(static_config["workdir"] + "/userconfig.json", "w") as f:
        json.dump(user_config, f)

VERSION = "10"

# Determine where the script is actually running from. When frozen by
# PyInstaller, __file__ points into the temporary extraction folder, so
# use the location of the executable instead.
if getattr(sys, "frozen", False):
    run_base_dir = os.path.dirname(os.path.realpath(sys.executable))
else:
    run_base_dir = os.path.dirname(os.path.realpath(__file__))

# Check to see if the user specified an explicit base directory
if len(sys.argv) >= 2:
    base_dir = sys.argv[1]
else:
    base_dir = run_base_dir

# Configure logging
logging.basicConfig(filename=base_dir + "/log.txt", encoding="utf-8",
    format='%(asctime)s %(message)s', level=logging.INFO)
logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))

logging.info("KC1FSZ NanoVNA Controller")
logging.info("Version is " + VERSION)
logging.info("Running from " + run_base_dir)
logging.info("Base directory is " + base_dir)

# Make sure the config file and static directories exist
if not os.path.exists(base_dir + "/config.ini"):
    logging.error("config.ini is not found")
    sys.exit(1)
if not os.path.exists(base_dir + "/static"):
    logging.error("static directory is not found")
    sys.exit(1)

# Load .ini file
config = configparser.ConfigParser()
config.read(base_dir + "/config.ini")
static_config = config["DEFAULT"]

logging.info("Working directory is " + static_config["workdir"])
logging.info("Listen port is " + static_config["listenport"])

calibration_config = { }
try:
    port_infos = nv.list_serial_ports()
except Exception:
    logging.warning("Unable to list the serial ports", exc_info=True)
    port_infos = []

for p in port_infos:
    if nv.is_ascii_nanovna(p):
        kind = " - NanoVNA"
    elif nv.is_binary_nanovna(p):
        kind = " - NanoVNA-V2/LiteVNA (binary protocol, not supported)"
    else:
        kind = ""
    logging.info("Found a serial port {} ({}, {}){}".format(
        p.device, (p.description or "").strip(), p.hwid, kind))

# Initial load of configuration properties
user_config = load_user_config()

# Default the USB port if none has been explicitly defined in the config
if not ("port" in user_config):
    user_config["port"] = nv.default_port(port_infos)
    logging.info("Defaulted serial port to " + user_config["port"])

    # Force a save to get the default
    save_user_config()
elif (new_port := nv.relocated_port(user_config["port"], port_infos)) is not None:
    logging.info("Configured serial port {} is gone, using the NanoVNA on {}".format(
        user_config["port"], new_port))
    user_config["port"] = new_port
    save_user_config()
else:
    logging.info("Using configured serial port " + user_config["port"])

# Default the number of sweep points
if not ("points" in user_config):
    user_config["points"] = nv.SCAN_POINTS
    save_user_config()
logging.info("Using " + str(user_config["points"]) + " sweep points")

nanovna = nv.Nanovna()
# Flask serves each request in its own thread, but the NanoVNA answers one
# command at a time: a status refresh during a sweep would otherwise mix up
# the commands and responses
nanovna_lock = threading.Lock()


def uses_nanovna(handler):
    """ Lets the decorated request handler use the NanoVNA exclusively. """
    @functools.wraps(handler)
    def wrapper(*args, **kwargs):
        with nanovna_lock:
            return handler(*args, **kwargs)
    return wrapper

# Flask routes
cli.show_server_banner = lambda *_: None
app = Flask(__name__)


@app.route("/static/<filename>")
def root2(filename):
    return send_file(base_dir + "/static/" + filename)


@app.route("/")
def root():
    """ Sends static home page. """
    return send_file(base_dir + "/static/index.html")


@app.route("/api/config", methods=["GET", "POST"])
def config():
    """ Allows the client to read and write the user configuration parameters. """
    if request.method == "POST":
        try:
            changes = nv.validate_config_update(request.form.to_dict())
        except Exception as ex:
            logging.warning("Invalid config update: " + str(ex))
            return jsonify({"error": True, "message": ex.args[0]})
        for key, value in changes.items():
            user_config[key] = value
            logging.info("Changed config value " + key + "=" + str(value))
        save_user_config()
    # The limits let the client correct the inputs the same way as the server
    result = dict(user_config)
    # These have their own requests
    result.pop("cables", None)
    result["points_limits"] = {
        "min": nv.MIN_SCAN_POINTS,
        "max": nv.MAX_SCAN_POINTS,
        "default": nv.SCAN_POINTS
    }
    return jsonify(result)


@app.route("/api/calibrate", methods=["GET"])
@uses_nanovna
def calibrate():

    try:
        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])

        if request.args["step"] == "0":
            nanovna.run_command("cal reset")
        elif request.args["step"] == "1":
            if request.args.get("cal_preset").strip() == "":
                raise Exception("Calibration preset is missing")
            calibration_config["cal_preset"] = int(request.args.get("cal_preset"))
        elif request.args["step"] == "2":
            if request.args.get("start_frequency_mhz").strip() == "":
                raise Exception("Start frequency is missing")
            try:
                start_frequency = int(float(request.args.get("start_frequency_mhz")) * 1000000)
            except Exception as ex:
                raise Exception("Invalid start frequency: " + str(ex))
            if request.args.get("end_frequency_mhz").strip() == "":
                raise Exception("End frequency is missing")
            try:
                end_frequency = int(float(request.args.get("end_frequency_mhz")) * 1000000)
            except Exception as ex:
                raise Exception("Invalid end frequency: " + str(ex))
            if start_frequency >= end_frequency:
                raise Exception("Frequency range was not valid")

            # Set the sweep range, with the configured number of points so
            # the calibration has the same resolution as the measurements
            nanovna.set_sweep_range(start_frequency, end_frequency, sweep_points())
        elif request.args["step"] == "3":
            # Cal short
            nanovna.run_command("cal short")
        elif request.args["step"] == "4":
            nanovna.run_command("cal open")
        elif request.args["step"] == "5":
            nanovna.run_command("cal load")
            nanovna.run_command("cal done")
            # Save the designated present
            nanovna.run_command("save " + str(calibration_config["cal_preset"]))

        return "OK"

    except Exception as ex:
        logging.error("Error in calibration", exc_info=True)
        result = {
            "error": True,
            "message": ex.args[0]
        }
        return jsonify(result)


@app.route("/api/status", methods=["GET"])
@uses_nanovna
def status():

    try:
        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])
        # Execute various status commands
        vbat_lines = nanovna.run_command("vbat")
        # Some firmware versions don't support vbat
        try:
            vbat = float(vbat_lines[0][:-2]) / 1000
        except (ValueError, IndexError):
            logging.warning("Unable to read battery voltage: " + str(vbat_lines))
            vbat = "N/A"
        version_lines = nanovna.run_command("version")
        info_lines = nanovna.run_command("info")
        sn_lines = nanovna.run_command("SN")
        # Firmware that doesn't support SN echoes back "SN?"
        if not sn_lines or sn_lines[0].strip() == "SN?":
            sn_lines = ["N/A"]

        result = {
            "version": version_lines[0],
            "voltage": vbat,
            "info": info_lines,
            "sn": "\n".join(sn_lines)
        }
        return result

    except Exception as ex:
        logging.error("Error in status", exc_info=True)
        result = {
            "error": True,
            "message": ex.args[0]
        }
        return jsonify(result)


def parse_mhz(args, name, label):
    """ Parses a request parameter given in MHz and returns it in Hz. """
    if args.get(name, "").strip() == "":
        raise Exception(label + " is missing")
    try:
        return int(float(args.get(name)) * 1000000)
    except Exception as ex:
        raise Exception("Invalid " + label.lower() + ": " + str(ex))


def parse_frequency_range(args):
    """ Parses the start/end frequency request parameters into Hz. """
    start_frequency = parse_mhz(args, "start_frequency_mhz", "Start frequency")
    end_frequency = parse_mhz(args, "end_frequency_mhz", "End frequency")
    if start_frequency >= end_frequency:
        raise Exception("Frequency range was not valid")
    return start_frequency, end_frequency


def sweep_points():
    """ The configured number of points to measure (default if not valid). """
    try:
        return nv.validate_config_update({"points": str(user_config.get("points", ""))})["points"]
    except Exception:
        return nv.SCAN_POINTS


@app.route("/api/cable_length", methods=["GET"])
@uses_nanovna
def cable_length():
    try:
        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])

        if request.args.get("cal_preset", "").strip() == "":
            raise Exception("Calibration preset is missing")
        cal_preset = int(request.args.get("cal_preset"))
        start_frequency, end_frequency = parse_frequency_range(request.args)
        velocity_factor = cable.parse_velocity_factor(request.args.get("velocity_factor"))

        nanovna.run_command("recall " + str(cal_preset))
        frequency_list, rc_list = nanovna.measure_s11(start_frequency, end_frequency, sweep_points())

        result = cable.measure_cable(frequency_list, rc_list, velocity_factor)
        result["error"] = False
        return jsonify(result)

    except Exception as ex:
        logging.error("Error in cable length", exc_info=True)
        result = {
            "error": True,
            "message": ex.args[0]
        }
        return jsonify(result)


@app.route("/api/tdr", methods=["GET"])
@uses_nanovna
def cable_tdr():
    try:
        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])

        if request.args.get("cal_preset", "").strip() == "":
            raise Exception("Calibration preset is missing")
        cal_preset = int(request.args.get("cal_preset"))
        max_length = tdr.parse_max_length(request.args.get("max_length_m"))
        max_frequency = parse_mhz(request.args, "max_frequency_mhz", "Maximum frequency")
        velocity_factor = cable.parse_velocity_factor(request.args.get("velocity_factor"))
        step_frequency, segments, points = tdr.plan_sweep(
            max_length, max_frequency, velocity_factor, sweep_points())

        nanovna.run_command("recall " + str(cal_preset))
        calibrated_range = nanovna.sweep_range()
        frequency_list, rc_list = nanovna.measure_s11_segments(
            tdr.segment_ranges(step_frequency, segments, points), points)

        result = tdr.analyze_tdr(frequency_list, rc_list, velocity_factor,
            step_frequency, points * segments)
        result["warnings"] = tdr.calibration_warnings(calibrated_range, step_frequency,
            step_frequency * points * segments) + result["warnings"]
        result["error"] = False
        return jsonify(result)

    except Exception as ex:
        logging.error("Error in cable TDR", exc_info=True)
        result = {
            "error": True,
            "message": ex.args[0]
        }
        return jsonify(result)


def cables_result(**values):
    """ The saved cables, with the given values added, as a JSON response. """
    cables = user_config.get("cables", {})
    result = {
        "error": False,
        "cables": [deembed.describe_cable(name, cables[name]) for name in sorted(cables, key=str.lower)],
        "cable_types": [{"key": key, "name": values[0], "velocity_factor": "{:.02f}".format(values[1])}
            for key, values in cable.CABLE_TYPES.items()]
    }
    result.update(values)
    return jsonify(result)


@app.route("/api/cables", methods=["GET"])
def list_cables():
    """ The cables that can be removed from a sweep, and the cable types. """
    return cables_result()


@app.route("/api/cables/measure", methods=["POST"])
@uses_nanovna
def measure_removable_cable():
    """ Measures a cable and saves it, to be removed from later sweeps. """
    try:
        form = request.form
        name = deembed.parse_name(form.get("name"))
        if form.get("cal_preset", "").strip() == "":
            raise Exception("Calibration preset is missing")
        cal_preset = int(form.get("cal_preset"))
        method = form.get("method")
        if method not in (deembed.METHOD_ANTENNA, deembed.METHOD_OPEN_SHORT):
            raise Exception("Unknown method")
        velocity_factor, loss_10, loss_100 = deembed.parse_cable_type(form)
        max_frequency = parse_mhz(form, "max_frequency_mhz", "Maximum frequency")

        if method == deembed.METHOD_ANTENNA:
            length = deembed.parse_positive(form.get("length_m"), "Cable length")
            step_frequency, segments, points = deembed.plan_antenna_sweep(
                length, max_frequency, velocity_factor, sweep_points())
            ranges = tdr.segment_ranges(step_frequency, segments, points)
        else:
            if max_frequency <= 2 * deembed.OPEN_SHORT_START_HZ:
                raise Exception("Maximum frequency is too low")
            points = sweep_points()
            ranges = [(deembed.OPEN_SHORT_START_HZ, max_frequency)]

        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])
        nanovna.run_command("recall " + str(cal_preset))
        calibrated_range = nanovna.sweep_range()
        frequency_list, rc_list = nanovna.measure_s11_segments(ranges, points)

        if method == deembed.METHOD_ANTENNA:
            result = deembed.estimate_with_antenna(frequency_list, rc_list, step_frequency,
                points * segments, length / (velocity_factor * cable.SPEED_OF_LIGHT),
                deembed.loss_from_db(length, loss_10, loss_100))
            far_end = None
        else:
            result, far_end = deembed.fit_open_or_short(
                frequency_list, rc_list, velocity_factor, (loss_10, loss_100))

        data = result.to_dict()
        data["velocity_factor"] = velocity_factor
        data["end_hz"] = ranges[-1][1]
        # A new dict, since another request may be reading the current one
        user_config["cables"] = {**user_config.get("cables", {}), name: data}
        save_user_config()
        logging.info("Saved cable {}: {}".format(name, data))

        return cables_result(
            measured=deembed.describe_cable(name, data),
            far_end=far_end,
            warnings=tdr.calibration_warnings(calibrated_range, ranges[0][0], ranges[-1][1])
                + result.warnings)

    except Exception as ex:
        logging.error("Error in cable measurement", exc_info=True)
        return jsonify({"error": True, "message": str(ex.args[0]) if ex.args else str(ex)})


@app.route("/api/cables/delete", methods=["POST"])
@uses_nanovna
def delete_cable():
    """ Deletes a saved cable. """
    cables = dict(user_config.get("cables", {}))
    name = request.form.get("name", "")
    if name not in cables:
        return jsonify({"error": True, "message": "Unknown cable: " + name})
    del cables[name]
    user_config["cables"] = cables
    save_user_config()
    logging.info("Deleted cable " + name)
    return cables_result()


@app.route("/api/sweep", methods=["GET", "POST"])
@uses_nanovna
def sweep():
    try:
        # Get connected to the NanoVNA
        nanovna.connect_if_necessary(user_config["port"])

        # Process request parameters
        one_row = request.args.get("one_row")
        
        if request.args.get("cal_preset").strip() == "":
            raise Exception("Calibration preset is missing")
        cal_preset = int(request.args.get("cal_preset"))
        start_frequency, end_frequency = parse_frequency_range(request.args)
        if request.args.get("step_frequency_mhz").strip() == "":
            step_count = 10
            step_frequency = (end_frequency - start_frequency) / step_count
        else:
            try:
                step_frequency = int(float(request.args.get("step_frequency_mhz")) * 1000000)
                if step_frequency < 0:
                    raise Exception("Step must be positive")
            except Exception as ex:
                raise Exception("Invalid step: " + str(ex))
            step_count = int((end_frequency - start_frequency) / step_frequency)
        if step_count > 50:
            raise Exception("There are too many steps")
        if step_count == 0:
            raise Exception("There are not enough steps")
        vswr_thresholds = analysis.parse_vswr_thresholds(request.args.get("vswr_thresholds", ""))
        cable_name = request.args.get("cable", "")
        stored_cable = user_config.get("cables", {}).get(cable_name)
        if cable_name != "" and stored_cable is None:
            raise Exception("Unknown cable: " + cable_name)

        nanovna.run_command("recall " + str(cal_preset))
        # Get the battery voltage in volts
        #vbat_lines = nv.run_command(ser, "vbat")
        #vbat = float(vbat_lines[0][:-2]) / 1000

        # Measure the frequencies and reflection coefficients of the range
        frequency_list, rc_list = nanovna.measure_s11(start_frequency, end_frequency, sweep_points())

        # Continue with the values at the far end of the cable, if requested
        removed_cable = None
        if stored_cable is not None:
            rc_list, rc_errors, removed_cable = deembed.remove_stored_cable(
                cable_name, stored_cable, frequency_list, rc_list)

        # Analyse the full-resolution sweep (before re-sampling) for the summary
        gamma_list = [abs(rc) for rc in rc_list]
        sweep_analysis = analysis.analyze_sweep(frequency_list, gamma_list, vswr_thresholds)

        # Convert to the shown values.  The VSWR is calculated from the
        # interpolated |Γ| below: it grows so fast near |Γ| = 1 that a single
        # such point would spoil the interpolated VSWRs around it
        z_list = [nanovna.reflection_coefficient_to_z(rc) for rc in rc_list]
        s11_list = [nanovna.reflection_coefficient_to_s11(rc) for rc in rc_list]
        # Make up the C and L data
        c_list = []
        l_list = []
        for i in range(0, len(frequency_list)):
            c_list.append(nanovna.reflection_coefficient_to_c(rc_list[i], frequency_list[i]))
            l_list.append(nanovna.reflection_coefficient_to_l(rc_list[i], frequency_list[i]))

        # Re-sample using the start/end/step provided by the user.  Linear
        # interpolation is automatically used
        frequency_space = np.linspace(start_frequency, end_frequency - step_frequency, step_count)
        result_frequencies = []

        result_gamma = []
        result_vswr = []
        result_zr = []
        result_zi = []
        result_zmag = []
        result_zphase = []
        result_s11 = []
        result_c = []
        result_l = []

        for frequency in frequency_space:
            result_frequencies.append(frequency)
            
            gamma = interp(frequency_list, gamma_list, frequency)
            result_gamma.append(gamma)
            result_vswr.append(nanovna.reflection_coefficient_to_vswr(gamma))
            
            z = interp(frequency_list, z_list, frequency)
            result_zr.append(z.real)
            result_zi.append(z.imag)
            result_zmag.append(abs(z))

            rc = interp(frequency_list, rc_list, frequency)
            result_zphase.append(np.angle(rc, True))

            s11 = interp(frequency_list, s11_list, frequency)
            result_s11.append(s11)

            c = interp(frequency_list, c_list, frequency)
            result_c.append(c)

            l = interp(frequency_list, l_list, frequency)
            result_l.append(l)

        # Find the lowest value
        min_vswr = min(result_vswr)
        for i in range(len(result_frequencies)):
            if result_vswr[i] == min_vswr:
                min_index = i
        # Format the result
        result = {
            "error": False,
            "analysis": sweep_analysis,
            "headers": ["{:.03f}".format(f / 1000000.0) for f in result_frequencies],
            "rows": [
                {
                    "header": "VSWR",
                    "cells": [analysis.fmt_vswr(v) for v in result_vswr]
                },
            ]
        }
        if one_row == "false":
            result["rows"].append(
                {
                    "header": "Real Z",
                    "cells": ["{:.02f}".format(v) for v in result_zr]
                })
            result["rows"].append(
                {
                    "header": "Imag Z",
                    "cells": ["{:.02f}".format(v) for v in result_zi]
                })
            result["rows"].append(
                {
                    "header": "Magnitude Z",
                    "cells": ["{:.02f}".format(v) for v in result_zmag]
                })
            result["rows"].append(
                {
                    "header": "Series C",
                    "cells": [ util.fmt_si(v, "F") for v in result_c]
                })
            result["rows"].append(
                {
                    "header": "Series L",
                    "cells": [ util.fmt_si(v, "H") for v in result_l]
                })
            result["rows"].append(
                {
                    "header": "S11 Return Loss",
                    "cells": [ "{:.00f}".format(v) for v in result_s11]
                })
            result["rows"].append(
                {
                    "header": "S11 Phase",
                    "cells": ["{:.00f}".format(v) for v in result_zphase]
                })

        if removed_cable is not None:
            result["removed_cable"] = removed_cable
            if one_row == "false":
                ranges = [deembed.vswr_range(gamma, interp(frequency_list, rc_errors["gamma"], f))
                    for f, gamma in zip(result_frequencies, result_gamma)]
                result["rows"].insert(1, {
                    "header": "VSWR Range",
                    "cells": [low + " to " + high for low, high in ranges]
                })
                for position, header, key in ((3, "Real Z Uncertainty", "real_z"),
                        (5, "Imag Z Uncertainty", "imag_z")):
                    result["rows"].insert(position, {
                        "header": header,
                        "cells": ["± {:.02f}".format(interp(frequency_list, rc_errors[key], f))
                            for f in result_frequencies]
                    })

        # Tweak the minimum VSWR with the best match annotation, unless nothing
        # matches at all
        if min_vswr <= analysis.MAX_SHOWN_VSWR:
            result.get("headers")[min_index] = result.get("headers")[min_index] + " best match"
        #result.get("rows")[0].get("cells")[min_index] = result.get("rows")[0].get("cells")[min_index] + " best match"

        return jsonify(result)

    except Exception as ex:
        logging.error("Error in sweep", exc_info=True)
        result = {
            "error": True,
            "message": ex.args[0]
        }
        return jsonify(result)


if __name__ == "__main__":
    app.run(host=static_config["listenhost"], port=static_config["listenport"])
