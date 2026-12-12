"""
Removal of a known cable from an S11 measurement (de-embedding): the NanoVNA
is calibrated at its own port, and the antenna is at the far end of a cable.

The cable is a uniform line described by four numbers: its impedance, its
one-way delay, and its conductor and dielectric loss.  With the propagation
γl = sqrt(Z·Y) of the whole length and the line impedance Zc = sqrt(Z/Y),
    Z = Z0 · (jωτ + 2a·sqrt(f)·(1 + j)),  Y = (jωτ + 2b·f) / Z0
(the j next to the conductor loss is the inductance inside the conductors,
which makes the delay slightly longer at low frequencies), the port sees
    Γ = (ρ + Γe·e^(-2γl)) / (1 + ρ·Γe·e^(-2γl)),  ρ = (Zc - 50) / (Zc + 50)
where Γe is the reflection of the antenna relative to Zc.  Solving for Γe
gives the antenna impedance without the cable.

Neither the velocity factor nor the length is needed for this, since the delay
is measured.  There are two ways to find the four numbers:
  * far end open or shorted: all of them follow from a fit of one sweep,
  * antenna attached: the antenna is unknown too, so only what can be told
    apart from it is measured.  The impedance follows from the reflection at
    the near end and the delay from the first arrival of the antenna's
    reflection, which are apart in time.  The loss can't be told apart from
    power taken by the antenna: it comes from the cable type, limited by the
    sweep (the antenna can't reflect more than it receives).
"""
import math
import numpy as np
import analysis
import cable
import tdr

REFERENCE_IMPEDANCE = 50.0
NEPERS_PER_DB = math.log(10.0) / 20.0

METHOD_ANTENNA = "antenna"
METHOD_OPEN_SHORT = "open_short"

# Reflections larger than this can't come from a cable and antenna; such
# points are measurement errors and are not used to find the cable
MAX_PASSIVE_GAMMA = 1.02
# The removal limits |Γ| to this, so that the VSWR stays finite and positive
GAMMA_LIMIT = 0.999
# More than this is reported as an inaccurate removal
GAMMA_WARNING = 1.03


class CableModel:
    """ A uniform lossy cable; see the module description. """

    def __init__(self, z0, delay_s, conductor_loss, dielectric_loss):
        """
        :param z0: Impedance in ohms at high frequencies
        :param delay_s: One-way delay in seconds at high frequencies
        :param conductor_loss: One-way loss in nepers at 1 MHz which grows
            with the square root of the frequency
        :param dielectric_loss: One-way loss in nepers at 1 MHz which grows
            with the frequency
        """
        self.z0 = float(z0)
        self.delay_s = float(delay_s)
        self.conductor_loss = float(conductor_loss)
        self.dielectric_loss = float(dielectric_loss)

    def changed(self, **values):
        """ A copy with the given parameters replaced. """
        result = {"z0": self.z0, "delay_s": self.delay_s,
            "conductor_loss": self.conductor_loss, "dielectric_loss": self.dielectric_loss}
        result.update(values)
        return CableModel(**result)

    def line(self, frequencies):
        """ The propagation γl and the line impedance Zc at the frequencies (Hz). """
        f = np.asarray(frequencies, dtype=float)
        mhz = f / 1e6
        delay = 2j * math.pi * f * self.delay_s
        series = delay + 2.0 * self.conductor_loss * np.sqrt(mhz) * (1.0 + 1.0j)
        shunt = delay + 2.0 * self.dielectric_loss * mhz
        # Separate roots: the product could cross the branch cut of the root
        return np.sqrt(series) * np.sqrt(shunt), self.z0 * np.sqrt(series) / np.sqrt(shunt)

    def loss_db(self, frequency_hz):
        """ One-way loss in dB of the matched cable. """
        return float(self.line([frequency_hz])[0][0].real) / NEPERS_PER_DB

    def _front(self, frequencies):
        gamma_l, zc = self.line(frequencies)
        return gamma_l, (zc - REFERENCE_IMPEDANCE) / (zc + REFERENCE_IMPEDANCE)

    def embed_end(self, frequencies, end):
        """ Γ at the port for a far end reflecting `end` relative to Zc. """
        gamma_l, rho = self._front(frequencies)
        x = np.asarray(end) * np.exp(-2.0 * gamma_l)
        return (rho + x) / (1.0 + rho * x)

    def embed(self, frequencies, rcs):
        """ Γ at the port for a load of the given Γ relative to 50 ohms. """
        _, rho = self._front(frequencies)
        rc = np.asarray(rcs, dtype=complex)
        return self.embed_end(frequencies, (rc - rho) / (1.0 - rho * rc))

    def remove_front(self, frequencies, rcs):
        """ Γ just inside the cable's near end, relative to Zc. """
        _, rho = self._front(frequencies)
        rc = np.asarray(rcs, dtype=complex)
        return (rc - rho) / (1.0 - rho * rc)

    def remove(self, frequencies, rcs):
        """ Γ of the load relative to 50 ohms, from Γ measured at the port. """
        gamma_l, rho = self._front(frequencies)
        end = self.remove_front(frequencies, rcs) * np.exp(2.0 * gamma_l)
        return (end + rho) / (1.0 + rho * end)


def loss_from_db(length_m, db_at_10_mhz, db_at_100_mhz):
    """
    The conductor and dielectric loss (as in CableModel) of a cable from its
    datasheet loss in dB per 100 m at 10 and 100 MHz.
    """
    # loss = a · sqrt(f) + b · f through both points, neither part negative
    root = math.sqrt(10.0)
    a = (10.0 * db_at_10_mhz - db_at_100_mhz) / (10.0 * root - 10.0)
    b = (db_at_100_mhz - 10.0 * a) / 100.0
    if b < 0.0:
        a, b = (db_at_10_mhz / root + db_at_100_mhz / 10.0) / 2.0, 0.0
    elif a < 0.0:
        a, b = 0.0, (db_at_10_mhz / 10.0 + db_at_100_mhz / 100.0) / 2.0
    scale = length_m / 100.0 * NEPERS_PER_DB
    return a * scale, b * scale


# ----- Finding the cable ----------------------------------------------------

# A point further than this from the median of its neighbours (and than this
# multiple of the usual deviation) is a measurement error
OUTLIER_MIN_DEVIATION = 0.1
OUTLIER_FACTOR = 8.0
OUTLIER_HALF_WINDOW = 4
# With an antenna attached, this many jumping points in a row are a sharp
# resonance, unless the reflection is larger than 1 there
MIN_RESONANCE_POINTS = 3
# More bad points than this make the sweep unusable
MAX_OUTLIER_FRACTION = 0.25

# Antenna attached: the cable end is searched this far around the delay
# expected from the cable type and length
DELAY_TOLERANCE = 0.1
# ... and a measured delay this far from the expected one is pointed out
DELAY_WARNING = 0.04
# The first peak at least this large, relative to the largest one in the
# searched part, is the arrival of the antenna's reflection
ARRIVAL_THRESHOLD = 0.25
# ... unless everything there is weaker than this.  A nearly matched load can
# begin with a reflection this weak, followed by a stronger one from inside it.
MIN_ARRIVAL = 0.02
# A reflection before the searched part, at least this large and larger than
# any in it, means a wrong length (looking from this many pulse widths after
# the connector)
MIN_EARLIER = 0.15
EARLIER_START_WIDTHS = 3.0
# Part of the leading edge (relative to the peak) the pulse is fitted to.  The
# antenna's own response follows the edge, so the top of the peak comes late.
EDGE_BOTTOM = 0.04
EDGE_TOP = 0.5
# Round trip of the cable in pulse widths needed to separate its two ends
MIN_ROUND_TRIP_WIDTHS = 5.0
# Capacitance at the feed point looks like a longer cable (a delay of C · Z0),
# so the delay is never known better than this: 0.7 ns is about 13 pF
DELAY_FLOOR_S = 0.7e-9
# Impedance: gated part of the round trip, and highest frequency used
GATE_FRACTION = 0.85
IMPEDANCE_MAX_HZ = 100e6
IMPEDANCE_FLOOR = 0.5
IMPEDANCE_LIMITS = (25.0, 150.0)
# Spread of the loss between cables of one type (and with their age)
LOSS_SPREAD = 0.25
# The loss limit from the sweep uses frequencies from here up, since a
# calibration is often inaccurate at the lowest frequencies
LOSS_MIN_HZ = 2e6
LOSS_PERCENTILE = 5.0
ITERATIONS = 6

# Open or shorted end: allowed RMS deviation of Γ from the model, relative to
# the reflection arriving from the far end (weak with a lossy cable).  A short
# antenna looks much like an open end, so the limit must be tight.
MAX_FIT_RMS = 0.03
FAIR_FIT_RMS = 0.015
# ... and a loss this many times the datasheet's means a load at the far end
MAX_LOSS_RATIO = 1.5
# The uncertainty is found from the slope over this part of it: the impedance
# depends so strongly on Γ near an open end that full steps would overshoot
ERROR_STEP = 0.05
# Change of the measured Γ used to find how much the removal magnifies an error
GAIN_STEP = 1e-6
# Least uncertainty (connectors, capacitance of an open end, calibration)
OPEN_SHORT_FLOORS = {"z0": 0.3, "delay_s": 0.05e-9, "loss": 0.05}
# Error of Γ which the cable parameters don't cover: the calibration at the port
# (the removal magnifies it), and the connector at the far end, whose effect
# grows with the frequency.  A 50 ohm load measured directly and through 3 m of
# cable differed by 0.005 to 0.008 up to 60 MHz, 0.03 at 150 MHz and 0.05 at
# 250 MHz (about 1.1 pF at the connector).
MEASUREMENT_ERROR = 0.015
MEASUREMENT_ERROR_PER_MHZ = 0.0002


class CableResult:
    """ A cable with the uncertainty of its parameters. """

    def __init__(self, model, method, z0_error, delay_error_s, loss_error, warnings=()):
        """
        :param loss_error: Relative error of the loss
        """
        self.model = model
        self.method = method
        self.z0_error = float(z0_error)
        self.delay_error_s = float(delay_error_s)
        self.loss_error = float(loss_error)
        self.warnings = list(warnings)

    def remove(self, frequencies, rcs):
        """
        Removes the cable from a measurement.

        :return: Γ of the antenna relative to 50 ohms, and the uncertainties
            of |Γ| and of the real and imaginary part of the impedance
        """
        model = self.model
        rc = model.remove(frequencies, rcs)
        loss = 1.0 + ERROR_STEP * self.loss_error
        variants = [m.remove(frequencies, rcs) for m in (
            model.changed(z0=model.z0 + ERROR_STEP * self.z0_error),
            model.changed(delay_s=model.delay_s + ERROR_STEP * self.delay_error_s),
            model.changed(conductor_loss=model.conductor_loss * loss,
                dielectric_loss=model.dielectric_loss * loss))]
        changes = [(v - rc) / ERROR_STEP for v in variants]
        # Change of |Γ| is the change along Γ; dZ = 2 · 50 · dΓ / (1 - Γ)²
        along = np.conj(rc) / np.maximum(np.abs(rc), 1e-9)
        slope = 2.0 * REFERENCE_IMPEDANCE / (1.0 - limit_gamma(rc)[0]) ** 2
        # The removal magnifies an error at the port, mainly by the loss
        gain = np.abs(model.remove(frequencies, np.asarray(rcs) + GAIN_STEP) - rc) / GAIN_STEP
        # The phase of the measurement error is unknown, so it counts fully everywhere
        base = (MEASUREMENT_ERROR * gain
            + MEASUREMENT_ERROR_PER_MHZ * np.asarray(frequencies, dtype=float) / 1e6)
        base_z = base * np.abs(slope)
        gamma_error = np.sqrt(base ** 2 + sum((c * along).real ** 2 for c in changes))
        real_error = np.sqrt(base_z ** 2 + sum((c * slope).real ** 2 for c in changes))
        imag_error = np.sqrt(base_z ** 2 + sum((c * slope).imag ** 2 for c in changes))
        return rc, gamma_error, real_error, imag_error

    def to_dict(self):
        """ The JSON-ready form stored in the user configuration. """
        return {
            "z0": self.model.z0, "delay_s": self.model.delay_s,
            "conductor_loss": self.model.conductor_loss,
            "dielectric_loss": self.model.dielectric_loss,
            "method": self.method, "z0_error": self.z0_error,
            "delay_error_s": self.delay_error_s, "loss_error": self.loss_error
        }

    @staticmethod
    def from_dict(data):
        return CableResult(
            CableModel(data["z0"], data["delay_s"], data["conductor_loss"], data["dielectric_loss"]),
            data["method"], data["z0_error"], data["delay_error_s"], data["loss_error"])


def limit_gamma(rcs):
    """
    Limits |Γ| to slightly below 1, keeping the phase.

    :return: The limited values and the number that were clearly above 1
    """
    rc = np.array(rcs, dtype=complex)
    magnitude = np.abs(rc)
    above = int(np.sum(magnitude > GAMMA_WARNING))
    over = magnitude > GAMMA_LIMIT
    rc[over] *= GAMMA_LIMIT / magnitude[over]
    return rc, above


def replace_outliers(f, rc, delay_s, keep_resonances=False):
    """
    Replaces single wrong points, e.g. from interference received by the
    antenna, by interpolation between their neighbours.  The phase rotation of
    the cable is taken out meanwhile, which makes the curve smooth.

    :param keep_resonances: Leave sharp resonances of an antenna as measured;
        replacing them would distort the impedance found for the cable
    :return: The corrected values and a mask of the replaced points
    """
    turn = np.exp(4j * math.pi * f * delay_s)
    smooth = rc * turn
    n = len(f)
    median = np.empty(n, dtype=complex)
    for i in range(n):
        part = smooth[max(0, i - OUTLIER_HALF_WINDOW):i + OUTLIER_HALF_WINDOW + 1]
        median[i] = np.median(part.real) + 1j * np.median(part.imag)
    deviation = np.abs(smooth - median)
    bad = (np.abs(rc) > MAX_PASSIVE_GAMMA) | (
        deviation > max(OUTLIER_MIN_DEVIATION, OUTLIER_FACTOR * float(np.median(deviation))))
    if keep_resonances:
        start = 0
        while start < n:
            end = start
            while end < n and bad[end]:
                end += 1
            if end - start >= MIN_RESONANCE_POINTS and np.all(np.abs(rc[start:end]) <= MAX_PASSIVE_GAMMA):
                bad[start:end] = False
            start = end + 1
    # The neighbours of a wrong point are usually affected too
    wide = bad.copy()
    wide[1:] |= bad[:-1]
    wide[:-1] |= bad[1:]
    if np.mean(wide) > MAX_OUTLIER_FRACTION:
        raise Exception("Too many of the measured points are wrong (reflection larger than 1 "
            "or jumping between neighbouring points). Check the calibration and the connection.")
    return np.where(wide, _interpolate(f, smooth, wide) / turn, rc), wide


def _interpolate(f, values, replaced):
    """ The values interpolated between the points that are not replaced. """
    good = ~replaced
    return np.interp(f, f[good], values[good].real) + 1j * np.interp(f, f[good], values[good].imag)


def _refill(f, rc, replaced, model):
    """
    Interpolates the replaced points again, now at the far end of the cable
    found so far: the reflection at the near end is then calculated instead of
    being blurred by the interpolation.
    """
    gamma_l, _ = model.line(f)
    end = _interpolate(f, model.remove_front(f, rc) * np.exp(2.0 * gamma_l), replaced)
    return np.where(replaced, model.embed_end(f, end), rc)


def _measure_impedance(f, rc, model, step_hz):
    """
    Finds the cable impedance from the reflection at its near end, separated
    from the antenna's reflection by the time of arrival.  It is evaluated over
    a band of higher frequencies, since the step response would be spoiled by
    calibration errors at the lowest ones.

    :return: The impedance and its uncertainty
    """
    n = len(f)
    round_trip = 2.0 * model.delay_s
    z0 = model.z0
    for _ in range(4):
        raw, window, _ = tdr.impulse_response(model.changed(z0=z0).remove_front(f, rc))
        size = len(raw)
        t = np.arange(size) / (step_hz * size)
        t = np.where(np.arange(size) > size // 2, t - 1.0 / step_hz, t)
        half_gate = GATE_FRACTION * round_trip
        gate = np.where(np.abs(t) < half_gate, np.cos(math.pi * t / (2.0 * half_gate)) ** 2, 0.0)
        # The same gate applied to an ideal reflection corrects the band edges
        ideal = np.fft.irfft(window, n=size)
        front = np.fft.rfft(raw * gate)[:n + 1] / np.fft.rfft(ideal * gate)[:n + 1]
        grid = step_hz * np.arange(n + 1)
        top = min(IMPEDANCE_MAX_HZ, 0.5 * grid[-1])
        low = min(1.0 / round_trip, 0.25 * top)
        band = front[(grid >= low) & (grid <= top)].real
        rho = float(np.mean(band))
        z0 *= (1.0 + rho) / (1.0 - rho)
        if not IMPEDANCE_LIMITS[0] <= z0 <= IMPEDANCE_LIMITS[1]:
            raise Exception("Unable to find the cable impedance. Is the cable connected "
                "directly to the NanoVNA?")
    parts = [float(np.mean(part)) for part in np.array_split(band, min(4, len(band)))]
    # A change of ρ by dρ changes the impedance by about 2 · Z0 · dρ
    return z0, math.hypot(IMPEDANCE_FLOOR, 2.0 * z0 * float(np.std(parts)))


def _measure_delay(f, rc, model, step_hz, expected_s):
    """
    Finds the one-way delay from the leading edge of the first reflection near
    the expected cable end, with the loss and dispersion of the cable removed.
    """
    gamma_l, _ = model.line(f)
    extra = gamma_l - 2j * math.pi * f * model.delay_s
    raw, window, _ = tdr.impulse_response(model.remove_front(f, rc) * np.exp(2.0 * extra))
    size = len(raw)
    sample_s = 1.0 / (step_hz * size)
    width = tdr._half_width_samples(window, size)
    round_trip = 2.0 * expected_s / sample_s
    if round_trip < MIN_ROUND_TRIP_WIDTHS * width:
        raise Exception("The cable is too short for this maximum frequency. Raise the maximum "
            "frequency, or measure the cable with its far end open or shorted.")
    h = raw / (np.fft.irfft(window, n=size)[0])
    magnitude = np.abs(h)
    tolerance = max(DELAY_TOLERANCE * round_trip, width)
    first, last = int(round_trip - tolerance), min(int(round_trip + tolerance), size - 2)
    # With a wrong length, the searched part may hold a later echo from the
    # antenna; the cable end is then an earlier and stronger reflection
    start = int(EARLIER_START_WIDTHS * width)
    if first > start:
        earlier = start + int(np.argmax(magnitude[start:first]))
        largest = float(np.max(magnitude[first:last + 1]))
        if magnitude[earlier] > max(MIN_EARLIER, largest) and magnitude[earlier] > magnitude[first]:
            raise Exception("The cable seems to end at about {:.0f} % of the given length. "
                "Check the cable length and type.".format(100.0 * earlier / round_trip))
    threshold = max(MIN_ARRIVAL, ARRIVAL_THRESHOLD * float(np.max(magnitude[first:last + 1])))
    peak = next((i for i in range(first, last + 1) if magnitude[i] >= threshold
        and magnitude[i] >= magnitude[i - 1] and magnitude[i] > magnitude[i + 1]), None)
    if peak is None:
        raise Exception("No reflection was found near the expected cable end. "
            "Check the cable length and type.")

    sign = 1.0 if h[peak] > 0 else -1.0
    top = peak
    while sign * h[top] > EDGE_TOP * magnitude[peak]:
        top -= 1
    bottom = top
    while sign * h[bottom] > EDGE_BOTTOM * magnitude[peak] and peak - bottom < 2.0 * width:
        bottom -= 1
    edge = np.arange(bottom, top + 1)
    pulse = np.roll(np.fft.irfft(window, n=size), size // 2)
    best = None
    for position in np.arange(top - 0.3 * width, top + 1.6 * width, width / 100.0):
        shape = np.interp(edge - position + size // 2, np.arange(size), pulse)
        fitted = float(shape @ h[edge]) / float(shape @ shape) * shape
        error = float(np.sum((h[edge] - fitted) ** 2))
        if best is None or error < best[0]:
            best = (error, position)
    if abs(best[1] - round_trip) > tolerance:
        raise Exception("The found reflection is too far from the expected cable end. "
            "Check the cable length and type.")
    return best[1] * sample_s / 2.0


def estimate_with_antenna(frequencies, rcs, step_hz, point_count, expected_delay_s, expected_loss):
    """
    Finds the cable from a wideband sweep with the antenna attached.

    :param frequencies: Measured frequencies in Hz on the harmonic grid
        (see tdr.plan_sweep)
    :param rcs: Complex reflection coefficients at those frequencies
    :param step_hz: Step of the grid
    :param point_count: Number of points of the grid
    :param expected_delay_s: One-way delay from the cable type and length
    :param expected_loss: Conductor and dielectric loss from the cable type
        and length, see loss_from_db
    :return: A CableResult
    """
    measured = tdr._on_grid(frequencies, rcs, step_hz, point_count)
    f = step_hz * np.arange(1, point_count + 1, dtype=float)
    rc, replaced = replace_outliers(f, measured, expected_delay_s, keep_resonances=True)

    model = CableModel(REFERENCE_IMPEDANCE, expected_delay_s, *expected_loss)
    usable = ~replaced & (f >= LOSS_MIN_HZ)
    limit = 1.0
    for _ in range(ITERATIONS):
        z0, z0_error = _measure_impedance(f, rc, model, step_hz)
        model = model.changed(z0=z0)
        delay_s = _measure_delay(f, rc, model, step_hz, expected_delay_s)
        # The antenna can't reflect more than it receives, so the loss is at
        # most what is missing from the reflection
        inside = np.clip(np.abs(model.remove_front(f, rc)[usable]), 1e-3, 1.0)
        nominal = CableModel(z0, delay_s, *expected_loss).line(f[usable])[0].real
        limit = float(np.percentile(-np.log(inside) / 2.0 / nominal, LOSS_PERCENTILE))
        scale = min(1.0, limit)
        model = CableModel(z0, delay_s, expected_loss[0] * scale, expected_loss[1] * scale)
        rc = _refill(f, rc, replaced, model)

    # The antenna's own response shifts the edge more with a lower bandwidth
    half = point_count // 2
    half_delay_s = None
    if 2.0 * expected_delay_s * step_hz * half > 2.0 * MIN_ROUND_TRIP_WIDTHS:
        half_delay_s = _measure_delay(f[:half], rc[:half], model, step_hz, expected_delay_s)
    change_s = DELAY_FLOOR_S if half_delay_s is None else abs(model.delay_s - half_delay_s)

    warnings = []
    difference = model.delay_s / expected_delay_s - 1.0
    if abs(difference) > DELAY_WARNING:
        warnings.append("The cable measures {:.0f} % {} than expected from its type and length. "
            "Check both; if they are right, the found reflection may not be the cable end.".format(
                abs(difference) * 100.0, "longer" if difference > 0 else "shorter"))
    if limit < 1.0 - LOSS_SPREAD:
        warnings.append("The cable loses at most {:.0f} % of the loss expected from its type and "
            "length. Check both.".format(max(0.0, limit) * 100.0))
    if change_s > 2.0 * DELAY_FLOOR_S:
        warnings.append("The delay depends on the frequency range, so the cable end is uncertain. "
            "Raise the maximum frequency.")
    count = int(np.sum(replaced))
    if count > 0:
        warnings.append("{} of {} measured points looked wrong and were left out ({}).".format(
            count, point_count, _describe_frequencies(f, replaced)))
    return CableResult(model, METHOD_ANTENNA, z0_error,
        math.hypot(DELAY_FLOOR_S, change_s), LOSS_SPREAD, warnings)


def _describe_frequencies(f, mask):
    """ The masked frequencies as a readable list of ranges in MHz. """
    ranges = []
    for i in np.nonzero(mask)[0]:
        if ranges and i == ranges[-1][1] + 1:
            ranges[-1][1] = i
        else:
            ranges.append([i, i])
    text = ["{:.1f}".format(f[a] / 1e6) if a == b else "{:.1f} to {:.1f}".format(f[a] / 1e6, f[b] / 1e6)
        for a, b in ranges[:6]]
    return ", ".join(text) + " MHz" + (" and others" if len(ranges) > 6 else "")


def fit_open_or_short(frequencies, rcs, velocity_factor=None, loss_db=None):
    """
    Finds the cable from a sweep with its far end open or shorted, by fitting
    all four parameters of the model.

    :param velocity_factor: Velocity factor of the cable type, if known
    :param loss_db: Loss of the cable type in dB per 100 m at 10 and 100 MHz,
        if known, to recognize a load at the far end
    :return: A CableResult and "open" or "short"
    """
    if len(frequencies) != len(rcs):
        raise Exception("Length error")
    if len(frequencies) < 10:
        raise Exception("Not enough measured points")
    f = np.array(frequencies, dtype=float)
    rc = np.array(rcs, dtype=complex)
    _, slope, _ = cable.fit_phase(f, rc)
    start_delay_s = -slope / (4.0 * math.pi)
    rotation_deg = math.degrees(-slope * (f[-1] - f[0]))
    if rotation_deg < cable.SHORT_ROTATION_DEG:
        raise Exception("The cable is too short or much too long for this frequency range, or no "
            "cable is connected. Raise the maximum frequency for a short cable, lower it for "
            "a long one.")
    if start_delay_s > cable.MAX_LENGTH_MARGIN / (4.0 * float(np.max(np.diff(f)))):
        raise Exception("The cable is too long for this frequency range. Lower the maximum "
            "frequency or raise Sweep Points on the Administration panel.")
    rc, replaced = replace_outliers(f, rc, start_delay_s)
    use = ~replaced

    mean_loss = -math.log(min(0.999, max(0.01, float(np.median(np.abs(rc)))))) / 2.0
    start = [REFERENCE_IMPEDANCE, start_delay_s,
        mean_loss / math.sqrt(float(np.mean(f)) / 1e6), 0.0]
    fits = [(_fit(f[use], rc[use], end, start), state) for end, state in ((1.0, "open"), (-1.0, "short"))]
    (values, errors, rms), state = min(fits, key=lambda item: item[0][2])
    arriving = np.abs(np.exp(-2.0 * CableModel(*values).line(f[use])[0]))
    relative_rms = rms / max(1e-6, math.sqrt(float(np.mean(arriving ** 2))))
    if relative_rms > MAX_FIT_RMS or not IMPEDANCE_LIMITS[0] <= values[0] <= IMPEDANCE_LIMITS[1]:
        raise Exception("The measurement doesn't look like a uniform cable with its far end open "
            "or shorted. With an antenna connected, choose the antenna method.")
    model = CableModel(*values)
    loss = float(np.mean(model.line(f)[0].real))
    loss_error = min(1.0, math.hypot(OPEN_SHORT_FLOORS["loss"], relative_rms / 2.0 / max(loss, 1e-6)))
    warnings = []
    if velocity_factor and loss_db and max(loss_db) > 0.0:
        length_m = model.delay_s * velocity_factor * cable.SPEED_OF_LIGHT
        typical = CableModel(model.z0, model.delay_s, *loss_from_db(length_m, *loss_db))
        ratio = model.loss_db(f[-1]) / typical.loss_db(f[-1])
        # The loss of a short cable at low frequencies is lost in the measurement
        # errors, which must not look like a load
        if ratio * (1.0 - loss_error) > MAX_LOSS_RATIO:
            raise Exception("The cable seems to lose {:.1f} times as much as is usual for its type, so "
                "it was not saved. Disconnect anything from its far end and check the cable type. If "
                "the cable really loses this much, choose the Custom type.".format(ratio))
    if relative_rms > FAIR_FIT_RMS:
        warnings.append("The measurement deviates noticeably from a uniform cable (adapters, "
            "connectors or damage). The removal will be less accurate.")
    count = int(np.sum(replaced))
    if count > 0:
        warnings.append("{} of {} measured points looked wrong and were left out ({}).".format(
            count, len(f), _describe_frequencies(f, replaced)))
    # The deviation from the model is systematic, so it adds to the noise
    z0_error = math.hypot(OPEN_SHORT_FLOORS["z0"], errors[0], 2.0 * model.z0 * rms)
    delay_error_s = math.hypot(OPEN_SHORT_FLOORS["delay_s"], errors[1],
        relative_rms / (4.0 * math.pi * f[-1]))
    return CableResult(model, METHOD_OPEN_SHORT, z0_error, delay_error_s, loss_error, warnings), state


def _fit(f, rc, end, start):
    """
    Levenberg-Marquardt fit of the model to a cable with the given far end.

    :return: The parameters, their standard errors and the RMS deviation
    """
    scale = np.array([10.0, 1e-9, 0.01, 0.001])
    # The impedance and delay must be positive, and neither loss negative
    lower = np.array([1.0, 1e-10, 0.0, 0.0])

    def residual(p):
        difference = CableModel(*(p * scale)).embed_end(f, end) - rc
        return np.concatenate((difference.real, difference.imag))

    def jacobian(p, r):
        columns = []
        for i in range(4):
            q = p.copy()
            q[i] += 1e-5
            columns.append((residual(q) - r) / 1e-5)
        return np.array(columns).T

    p = np.array(start) / scale
    r = residual(p)
    damping = 1e-3
    for _ in range(100):
        j = jacobian(p, r)
        a = j.T @ j
        step = np.linalg.lstsq(a + damping * np.diag(np.diag(a) + 1e-12), -j.T @ r, rcond=None)[0]
        q = np.maximum(p + step, lower / scale)
        new = residual(q)
        if new @ new < r @ r:
            done = np.max(np.abs(q - p)) < 1e-7
            p, r = q, new
            damping = max(damping / 5.0, 1e-9)
            if done:
                break
        else:
            damping *= 5.0
            if damping > 1e9:
                break
    j = jacobian(p, r)
    covariance = np.linalg.pinv(j.T @ j) * float(r @ r) / max(1, len(r) - 4)
    errors = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    return p * scale, errors * scale, math.sqrt(float(np.mean(r ** 2)) * 2.0)


# ----- Requests and results of the web interface ----------------------------

MAX_NAME_LENGTH = 60
# More points than this with |Γ| above 1 after the removal mean a wrong cable
MAX_ABOVE_FRACTION = 0.02
# An open or shorted cable is measured from here up
OPEN_SHORT_START_HZ = 1000000
# The measured range reaches this many cable lengths, so that an antenna which
# rings for long isn't folded back onto the cable; less for a long cable when
# there are not enough points
RANGE_FACTORS = (4.0, 3.0, 2.0, 1.3)
# At least about this many points are measured also for a short cable, since
# single wrong points can be recognized only among close neighbours
MIN_ANTENNA_POINTS = 500


def parse_name(text):
    """ Parses the name a cable is saved under. """
    name = " ".join((text or "").split())
    if name == "":
        raise Exception("Cable name is missing")
    if len(name) > MAX_NAME_LENGTH:
        raise Exception("Cable name is too long (at most {} characters)".format(MAX_NAME_LENGTH))
    return name


def parse_positive(text, label):
    """ Parses a number which must be positive. """
    if text is None or text.strip() == "":
        raise Exception(label + " is missing")
    try:
        value = float(text)
    except ValueError:
        raise Exception("Invalid " + label.lower() + ": " + text.strip())
    if not math.isfinite(value) or value <= 0.0:
        raise Exception("Invalid " + label.lower() + ": " + text.strip() + " (must be greater than 0)")
    return value


def parse_cable_type(form):
    """
    :param form: The posted values; a custom type has its own velocity factor
        and loss at 100 MHz (which is needed with an antenna attached only)
    :return: The velocity factor and the loss in dB per 100 m at 10 and 100 MHz
    """
    key = form.get("cable_type", "")
    if key == "custom":
        velocity_factor = cable.parse_velocity_factor(form.get("velocity_factor"))
        if form.get("method") != METHOD_ANTENNA:
            return velocity_factor, 0.0, 0.0
        loss = parse_positive(form.get("loss_db"), "Cable loss")
        return velocity_factor, loss / math.sqrt(10.0), loss
    if key not in cable.CABLE_TYPES:
        raise Exception("Unknown cable type: " + key)
    return cable.CABLE_TYPES[key][1:]


def plan_antenna_sweep(length_m, max_frequency_hz, velocity_factor, max_segment_points):
    """ Chooses the frequency grid for estimate_with_antenna; see tdr.plan_sweep. """
    segment_points = min(max_segment_points, MIN_ANTENNA_POINTS)
    segments = min(tdr.MAX_SEGMENTS, int(math.ceil(MIN_ANTENNA_POINTS / segment_points)))
    step_hz = int(max_frequency_hz // (segments * segment_points))
    if step_hz >= tdr.MIN_STEP_HZ and velocity_factor * cable.SPEED_OF_LIGHT / (
            2.0 * step_hz) >= RANGE_FACTORS[0] * tdr.RANGE_MARGIN * length_m:
        return step_hz, segments, segment_points

    # A longer cable needs a smaller step
    best = None
    for factor in RANGE_FACTORS:
        try:
            plan = tdr.plan_sweep(factor * length_m, max_frequency_hz, velocity_factor, max_segment_points)
        except Exception:
            if factor == RANGE_FACTORS[-1] and best is None:
                raise
            continue
        end_hz = plan[0] * plan[1] * plan[2]
        if best is None or end_hz > 1.05 * best[0]:
            best = (end_hz, plan)
        if end_hz >= 0.95 * max_frequency_hz:
            break
    return best[1]


def _fmt(value, digits=2):
    return "{:.{}f}".format(value, digits)


def describe_cable(name, data):
    """ The JSON-ready description of a stored cable. """
    result = CableResult.from_dict(data)
    model = result.model
    metres_per_second = data["velocity_factor"] * cable.SPEED_OF_LIGHT
    return {
        "name": name,
        "method": "antenna attached, approximate" if result.method == METHOD_ANTENNA
            else "far end open or shorted, accurate",
        "impedance": _fmt(model.z0, 1),
        "impedance_error": _fmt(result.z0_error, 1),
        "delay_ns": _fmt(model.delay_s * 1e9),
        "delay_error_ns": _fmt(result.delay_error_s * 1e9),
        "length_m": _fmt(model.delay_s * metres_per_second),
        "length_error_m": _fmt(result.delay_error_s * metres_per_second),
        "velocity_factor": _fmt(data["velocity_factor"], 3),
        "losses": [{"frequency_mhz": str(mhz), "loss_db": _fmt(model.loss_db(mhz * 1e6)),
            "loss_error_db": _fmt(model.loss_db(mhz * 1e6) * result.loss_error)}
            for mhz in (3, 10, 30)],
        "end_frequency_mhz": _fmt(data["end_hz"] / 1e6, 1)
    }


def remove_stored_cable(name, data, frequencies, rcs):
    """
    Removes a stored cable from a sweep.

    :return: The reflection coefficients at the far end of the cable (a list),
        a dict of lists with the uncertainty of each point (gamma, real_z and
        imag_z), and the JSON-ready notes for the user
    """
    result = CableResult.from_dict(data)
    measured = np.array(rcs, dtype=complex)
    removed, error, real_error, imag_error = result.remove(frequencies, measured)
    rc, above = limit_gamma(removed)

    warnings = []
    bad = np.abs(measured) > MAX_PASSIVE_GAMMA
    if np.any(bad):
        warnings.append("At {} of {} points the NanoVNA measured a reflection larger than 1, which an "
            "antenna can't cause ({}). Don't rely on the values there.".format(
                int(np.sum(bad)), len(rc), _describe_frequencies(np.asarray(frequencies), bad)))
    # A few are just next to the wrong points
    if above - int(np.sum(bad)) > max(2, MAX_ABOVE_FRACTION * len(rc)):
        warnings.append("At {} of {} points the reflection is larger than 1 after removing the cable. "
            "The saved cable probably has too much loss or isn't the connected one.".format(
                above - int(np.sum(bad)), len(rc)))
    if frequencies[-1] > 1.05 * data["end_hz"]:
        warnings.append("The sweep goes above {:.1f} MHz, up to which the cable was measured.".format(
            data["end_hz"] / 1e6))

    # A wrong point must not become the best match
    valid = np.where(bad, np.inf, np.abs(rc))
    best = int(np.argmin(valid))
    low, high = vswr_range(abs(rc[best]), error[best])
    notes = {
        "name": name,
        "approximate": result.method == METHOD_ANTENNA,
        "best_frequency_mhz": "{:.03f}".format(frequencies[best] / 1e6),
        "best_vswr_low": low,
        "best_vswr_high": high,
        "warnings": warnings
    }
    return [complex(v) for v in rc], {
        "gamma": [float(v) for v in error],
        "real_z": [float(v) for v in real_error],
        "imag_z": [float(v) for v in imag_error]
    }, notes


def vswr_range(gamma, error):
    """ The formatted lowest and highest VSWR for |Γ| and its uncertainty. """
    texts = []
    for value in (max(0.0, gamma - error), gamma + error):
        vswr = analysis.gamma_to_vswr(value)
        texts.append("∞" if vswr > 999.0 else _fmt(vswr))
    return tuple(texts)
