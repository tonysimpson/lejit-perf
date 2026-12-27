"""
A flight planner parsing 100 routes, from rally plans ("C83|Start Taxi|6:00 Runup|0:30 ...
Climb|5500|5:00 ... 343@4 126kts ...") to airway routes ("KSJC SUNOL RBL V23 SEA KRNT"): each
word of a route is matched against regexps for leg kinds, wind and airspeed modifiers and rally
legs, looked up among user waypoints (their latitudes and longitudes parsed by regexp too) and
84,010 FAA waypoints, and airways expanded to their fixes. One iteration parses every route
five times, as JetStream's does; the check then computes each plan (distances, headings, wind
and times) and compares its route and times with the expected ones.

Python port of JetStream 3's FlightPlanner (workloads/RexBench/FlightPlanner), originally from
RexBench by Apple Inc.; licence in licenses/flight_planner.txt. The FAA waypoints and airways
and the expected plans are in flight_planner_data/ as JSON, converted from the original's JS.
All regexps use re.ASCII, since JS's \\d and case-insensitive matching are ASCII-only.
"""

import gzip
import json
import math
import os
import re

import pyperf

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'flight_planner_data')

EARTH_RADIUS = 3440  # in nautical miles
TWO_PI = math.pi * 2
DEGREE_CHARACTER = "\u00b0"
FLAGS = re.I | re.A

_faa_waypoints = None
_faa_airways = None


def status(text):
    pass  # the original logs these with console.debug


def error(text):
    raise AssertionError("Error: " + text)


def js_round(x):
    """Math.round: halves round up"""
    r = math.floor(x)
    return int(r + 1 if x - r >= 0.5 else r)


def to_radians(x):
    return x * math.pi / 180


def to_degrees(x):
    return x * 180 / math.pi


def distance_from_speed_and_time(speed, time):
    return speed * time.hours()


LAT_RE = re.compile(r"""^([NS\-])?(90|[0-8]?\d)(?:( [0-5]?\d\.\d{0,3})'?|(\.\d{0,6})|( ([0-5]?\d)" ?([0-5]?\d)'?))?""", FLAGS)


def decimal_latitude_from_string(latitude_string):
    if not isinstance(latitude_string, str):
        return 0
    match = LAT_RE.match(latitude_string)
    if not match:
        return 0
    sign = 1
    if match.group(1) and (match.group(1).upper() == "S" or match.group(1) == "-"):
        sign = -1
    result = float(match.group(2))
    if result != 90:
        if match.group(3):
            # e.g. N37 42.874
            result = result + float(match.group(3)) / 60
        elif match.group(4):
            # e.g. N37.30697
            result = result + float(match.group(4))
        elif match.group(5):
            # e.g. N37 18" 27'
            degrees = float(match.group(6))
            minutes = float(match.group(7))
            result = result + (degrees + minutes / 60) / 60
    return result * sign


LONG_RE = re.compile(r"""^([EW\-]?)(180|(?:1[0-7]|\d)?\d)(?:( [0-5]?\d\.\d{0,3})|(\.\d{0,6})|( ([0-5]?\d)" ?([0-5]?\d)'?)?)""", FLAGS)


def decimal_longitude_from_string(longitude_string):
    if not isinstance(longitude_string, str):
        return 0
    match = LONG_RE.match(longitude_string)
    if not match:
        return 0
    sign = 1
    if match.group(1) and (match.group(1).upper() == "W" or match.group(1) == "-"):
        sign = -1
    result = float(match.group(2))
    if result != 180:
        if match.group(3):
            # e.g. W121 53.254
            result = result + float(match.group(3)) / 60
        elif match.group(4):
            # e.g. W121.8876
            result = result + float(match.group(4))
        elif match.group(5):
            # e.g. W121 53" 15'
            degrees = float(match.group(6))
            minutes = float(match.group(7))
            result = result + (degrees + minutes / 60) / 60
    return result * sign


TIME_RE = re.compile(r"^([0-9][0-9]?)(?::([0-5][0-9]))?(?::([0-5][0-9]))?$", re.A)


def _trunc_div(a, b):
    q = abs(a) // b
    return q if a >= 0 else -q


def _js_rem(a, b):
    r = abs(a) % b
    return r if a >= 0 else -r


class Time:
    def __init__(self, time=None):
        if isinstance(time, str):
            match = TIME_RE.match(time)
            if not match:
                self._seconds = 0
                return
            if match.group(3):
                hours = int(match.group(1))
                minutes = int(match.group(2))
                seconds = int(match.group(3))
                self._seconds = (hours * 60 + minutes) * 60 + seconds
            elif match.group(2):
                minutes = int(match.group(1))
                seconds = int(match.group(2))
                self._seconds = minutes * 60 + seconds
            else:
                self._seconds = int(match.group(1))
            return
        if isinstance(time, (int, float)):
            self._seconds = js_round(time)
            return
        self._seconds = 0

    def add(self, other_time):
        return Time(self._seconds + other_time._seconds)

    @staticmethod
    def difference_between(time2, time1):
        return Time(time2.seconds() - time1.seconds())

    def seconds(self):
        return self._seconds

    def minutes(self):
        return self._seconds / 60

    def hours(self):
        return self._seconds / 3600

    def __str__(self):
        result = ""
        seconds = _js_rem(self._seconds, 60)
        if seconds < 0:
            result = "-"
            seconds = -seconds
        minutes = _trunc_div(self._seconds, 60)
        hours = _trunc_div(minutes, 60)
        minutes = _js_rem(minutes, 60)
        if hours:
            result = result + str(hours) + ":"
        if minutes < 10 and hours:
            result = result + "0"
        result = result + str(minutes) + ":"
        if seconds < 10:
            result = result + "0"
        return result + str(seconds)


class GeoLocation:
    def __init__(self, latitude, longitude):
        self.latitude = latitude
        self.longitude = longitude

    def latitude_string(self):
        latitude = self.latitude
        prefix = "N"
        if latitude < 0:
            latitude = -latitude
            prefix = "S"
        degrees = math.floor(latitude)
        minutes = "%.3f" % ((latitude - degrees) * 60)
        filler = " " if float(minutes) < 10 else ""
        return prefix + str(degrees) + DEGREE_CHARACTER + filler + minutes + "'"

    def longitude_string(self):
        longitude = self.longitude
        prefix = "E"
        if longitude < 0:
            longitude = -longitude
            prefix = "W"
        degrees = math.floor(longitude)
        minutes = "%.3f" % ((longitude - degrees) * 60)
        filler = " " if float(minutes) < 10 else ""
        return prefix + str(degrees) + DEGREE_CHARACTER + filler + minutes + "'"

    def distance_to(self, other):
        d_lat = to_radians(other.latitude - self.latitude)
        d_lon = to_radians(other.longitude - self.longitude)
        a = (math.sin(d_lat / 2) * math.sin(d_lat / 2) +
             math.cos(to_radians(self.latitude)) * math.cos(to_radians(other.latitude)) *
             math.sin(d_lon / 2) * math.sin(d_lon / 2))
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
        return EARTH_RADIUS * c

    def bearing_from(self, other, magnetic_variation=0):
        d_lon = to_radians(self.longitude - other.longitude)
        this_lat = to_radians(self.latitude)
        other_lat = to_radians(other.latitude)
        y = math.sin(d_lon) * math.cos(to_radians(self.latitude))
        x = math.cos(other_lat) * math.sin(this_lat) - math.sin(other_lat) * math.cos(this_lat) * math.cos(d_lon)
        return (to_degrees(math.atan2(y, x)) + 720 + magnetic_variation) % 360

    def bearing_to(self, other, magnetic_variation=0):
        d_lon = to_radians(other.longitude - self.longitude)
        this_lat = to_radians(self.latitude)
        other_lat = to_radians(other.latitude)
        y = math.sin(d_lon) * math.cos(to_radians(other.latitude))
        x = math.cos(this_lat) * math.sin(other_lat) - math.sin(this_lat) * math.cos(other_lat) * math.cos(d_lon)
        return (to_degrees(math.atan2(y, x)) + 720 + magnetic_variation) % 360

    def location_from(self, bearing, distance, magnetic_variation=0):
        bearing_radians = to_radians(bearing - magnetic_variation)
        this_lat = to_radians(self.latitude)
        angular_distance = distance / EARTH_RADIUS
        lat = math.asin(math.sin(this_lat) * math.cos(angular_distance) +
                        math.cos(this_lat) * math.sin(angular_distance) * math.cos(bearing_radians))
        lon = to_radians(self.longitude) + math.atan2(
            math.sin(bearing_radians) * math.sin(angular_distance) * math.cos(this_lat),
            math.cos(angular_distance) - math.sin(this_lat) * math.sin(lat))
        return GeoLocation(to_degrees(lat), to_degrees(lon))

    def __str__(self):
        return "(" + self.latitude_string() + ", " + self.longitude_string() + ")"


class FaaWaypoints:
    def __init__(self):
        self.waypoints = _faa_waypoints

    def find(self, waypoint):
        return self.waypoints.get(waypoint)


class FaaAirways:
    def __init__(self):
        self.airways = _faa_airways

    def is_airway(self, identifier):
        return bool(self.airways.get(identifier))

    def resolve_airway(self, airway_id, entry_point, exit_point):
        airway = self.airways.get(airway_id)
        if not airway:
            return ""
        fixes = airway["fixes"]
        entry_index = fixes.index(entry_point) if entry_point in fixes else -1
        exit_index = fixes.index(exit_point) if exit_point in fixes else -1
        if entry_index == -1 or exit_index == -1:
            return ""
        stride = 1 if entry_index <= exit_index else -1
        route = []
        idx = entry_index
        while idx != exit_index:
            route.append(fixes[idx])
            idx = idx + stride
        route.append(fixes[exit_index])
        return route


class UserWaypoints:
    def __init__(self):
        self.waypoints = {}

    def clear(self):
        self.waypoints = {}

    def find(self, waypoint):
        return self.waypoints.get(waypoint)

    def update(self, name, description, latitude, longitude):
        if isinstance(latitude, str):
            latitude = decimal_latitude_from_string(latitude)
        if isinstance(longitude, str):
            longitude = decimal_longitude_from_string(longitude)
        self.waypoints[name.upper()] = {
            "name": name,
            "description": description,
            "latitude": latitude,
            "longitude": longitude,
        }


faa_waypoints = None
faa_airways = None
user_waypoints = UserWaypoints()


class EngineConfig:
    all_configs = []
    all_configs_by_type = {}
    TAXI, RUNUP, TAKEOFF, CLIMB, CRUISE, PATTERN = range(6)

    def __init__(self, type, fuel_flow, true_airspeed):
        self.type = type
        self._fuel_flow = fuel_flow
        self._true_airspeed = true_airspeed

    def true_airspeed(self):
        return self._true_airspeed

    def fuel_flow(self):
        return self._fuel_flow

    @classmethod
    def append_config(cls, type, fuel_flow, true_airspeed):
        if type in cls.all_configs_by_type:
            status("Duplicate Engine configuration: " + type)
            return
        new_config = EngineConfig(type, fuel_flow, true_airspeed)
        cls.all_configs.append(new_config)
        cls.all_configs_by_type[type] = new_config

    @classmethod
    def get_config(cls, n):
        if n >= len(cls.all_configs):
            return None
        return cls.all_configs[n]


class Leg:
    type = None
    special_update_forward = None

    def __init__(self, fix, location):
        self.previous = None
        self.next = None
        self.fix = fix
        self.location = location
        self.original_location = None
        self.course = 0
        self.distance = 0
        self.true_airspeed = 0
        self.wind_direction = 0
        self.wind_speed = 0
        self.heading = 0
        self.est_gs = 0
        self.start_flight_timing = False
        self.stop_flight_timing = False
        self.engine_config = EngineConfig.CRUISE
        self.fuel_flow = 0
        self.distance_remaining = 0
        self.estimated_time_enroute = None
        self.est_time_remaining = 0
        self.est_fuel = 0

    def fix_name(self):
        return self.fix

    def __str__(self):
        return self.fix

    def set_previous(self, leg):
        self.previous = leg

    def previous_leg(self):
        return self.previous

    def set_next(self, leg):
        self.next = leg

    def next_leg(self):
        return self.next

    def set_wind(self, wind_direction, wind_speed):
        self.wind_direction = wind_direction
        self.wind_speed = wind_speed

    def is_same_wind(self, wind_direction, wind_speed):
        return self.wind_direction == wind_direction and self.wind_speed == wind_speed

    def wind_to_string(self):
        if not self.wind_speed:
            return ""
        return str(self.wind_direction if self.wind_direction else "360") + "@" + str(self.wind_speed)

    def set_true_airspeed(self, true_airspeed):
        self.true_airspeed = true_airspeed

    def is_standard_true_airspeed(self):
        engine_config = EngineConfig.get_config(self.engine_config)
        return self.true_airspeed == engine_config.true_airspeed()

    def true_airspeed_to_string(self):
        return str(self.true_airspeed) + "kts"

    def update_distance_and_bearing(self, other):
        self.distance = self.location.distance_to(other)
        self.course = js_round(self.location.bearing_from(other))
        if self.estimated_time_enroute is None and self.est_gs != 0:
            seconds = js_round(self.distance * 3600 / self.est_gs)
            self.estimated_time_enroute = Time(seconds)
        if self.estimated_time_enroute.seconds():
            self.est_fuel = self.fuel_flow * self.estimated_time_enroute.hours()

    def propagate_wind(self):
        wind_direction = self.wind_direction
        wind_speed = self.wind_speed
        wind_direction = (wind_direction + 360) % 360
        if not wind_direction:
            wind_direction = 360
        curr_leg = self
        while curr_leg:
            curr_leg.wind_direction = wind_direction
            curr_leg.wind_speed = wind_speed
            if curr_leg.stop_flight_timing:
                break
            curr_leg = curr_leg.next_leg()

    def update_for_wind(self):
        if not self.wind_speed or not self.true_airspeed:
            self.heading = self.course
            self.est_gs = self.true_airspeed
            return
        wind_direction_radians = to_radians(self.wind_direction)
        course_radians = to_radians(self.course)
        swc = (self.wind_speed / self.true_airspeed) * math.sin(wind_direction_radians - course_radians)
        if abs(swc) > 1:
            status("Wind to strong to fly!")
            return
        heading_radians = course_radians + math.asin(swc)
        if heading_radians < 0:
            heading_radians += TWO_PI
        if heading_radians > TWO_PI:
            heading_radians -= TWO_PI
        ground_speed = (self.true_airspeed * math.sqrt(1 - swc * swc) -
                        self.wind_speed * math.cos(wind_direction_radians - course_radians))
        if ground_speed < 0:
            status("Wind to strong to fly!")
            return
        self.est_gs = ground_speed
        self.heading = js_round(to_degrees(heading_radians))

    def calculate(self):
        engine_config = EngineConfig.get_config(self.engine_config)
        if not self.true_airspeed:
            self.true_airspeed = engine_config.true_airspeed()
        self.fuel_flow = engine_config.fuel_flow()
        self.update_for_wind()

    def update_forward(self):
        if self.special_update_forward:
            self.special_update_forward()

        previous_leg = self.previous_leg()
        have_previous = True
        if not previous_leg:
            have_previous = False
            previous_leg = self
            if not self.estimated_time_enroute:
                self.estimated_time_enroute = Time(0)

        this_leg_type = self.type
        if this_leg_type == "Climb" and have_previous:
            self.location = previous_leg.location
        else:
            self.update_distance_and_bearing(previous_leg.location)
            self.update_for_wind()
            next_leg = self.next_leg()
            previous_leg_type = previous_leg.type
            if have_previous:
                if previous_leg_type == "Climb":
                    climb_distance = distance_from_speed_and_time(previous_leg.est_gs, previous_leg.climb_time)
                    if climb_distance < self.distance:
                        climb_start_location = previous_leg.location
                        climb_end_location = climb_start_location.location_from(self.course, climb_distance)
                        previous_leg.location = climb_end_location
                        previous_leg.update_distance_and_bearing(climb_start_location)
                        self.estimated_time_enroute = None
                        self.update_distance_and_bearing(climb_end_location)
                    else:
                        status("Not enough distance to climb in leg #undefined")
                elif (this_leg_type == "Left" or this_leg_type == "Right") and next_leg and next_leg.location:
                    standard_rate_circumference = self.true_airspeed / 30
                    standard_rate_radius = standard_rate_circumference / TWO_PI
                    offset_inbound_bearing = 360 + previous_leg.course + (-90 if this_leg_type == "Left" else 90)
                    offset_inbound_bearing = js_round((offset_inbound_bearing + 360) % 360)
                    # save the original location
                    if not previous_leg.original_location:
                        previous_leg.original_location = previous_leg.location
                    previous_location = previous_leg.original_location
                    inbound_location = previous_location.location_from(offset_inbound_bearing, standard_rate_radius)
                    bearing_to_next = js_round(next_leg.location.bearing_from(previous_location))
                    offset_outbound_bearing = bearing_to_next + (90 if this_leg_type == "Left" else -90)
                    offset_outbound_bearing = (offset_outbound_bearing + 360) % 360
                    outbound_location = previous_location.location_from(offset_outbound_bearing, standard_rate_radius)
                    if this_leg_type == "Left":
                        turn_angle = 360 + bearing_to_next - previous_leg.course
                    else:
                        turn_angle = 360 + previous_leg.course - bearing_to_next
                    turn_angle = (turn_angle + 360) % 360
                    total_degrees = turn_angle + 360 * self.extra_turns
                    seconds_in_turn = js_round(total_degrees / 3)
                    self.estimated_time_enroute = Time(js_round((turn_angle + 360 * self.extra_turns) / 3))
                    self.est_fuel = self.fuel_flow * self.estimated_time_enroute.hours()
                    self.location = outbound_location
                    self.distance = distance_from_speed_and_time(self.true_airspeed, self.estimated_time_enroute)
                    previous_leg.location = inbound_location
                    prev_prev_leg = previous_leg.previous_leg()
                    if prev_prev_leg and prev_prev_leg.location:
                        previous_leg.estimated_time_enroute = None
                        previous_leg.update_distance_and_bearing(prev_prev_leg.location)

    def update_backward(self):
        next_leg = self.next_leg()
        if next_leg:
            distance_remaining = next_leg.distance_remaining
            time_remaining = next_leg.est_time_remaining
        else:
            distance_remaining = 0
            time_remaining = Time(0)
        if self.stop_flight_timing or time_remaining.seconds():
            self.distance_remaining = distance_remaining + self.distance
            self.est_time_remaining = time_remaining.add(self.estimated_time_enroute)
        else:
            self.est_time_remaining = Time(0)


RALLY_LEG_WITH_FIX_RE = re.compile(r"^([0-9a-z.]{3,16})\|(START|TIMING)", FLAGS)


class RallyLeg(Leg):
    start_location = None
    start_fix = ""
    total_taxi_time = Time(0)
    taxi_segments = []

    def __init__(self, type, fix, location, engine_config):
        Leg.__init__(self, fix, location)
        self.type = type
        self.engine_config = engine_config

    def fix_name(self):
        return self.type

    def __str__(self):
        return self.fix_name()

    @staticmethod
    def reset():
        RallyLeg.start_location = None
        RallyLeg.start_fix = ""
        RallyLeg.total_taxi_time = Time(0)
        RallyLeg.taxi_segments = []

    @staticmethod
    def fix_needed(fix):
        match = RALLY_LEG_WITH_FIX_RE.match(fix)
        if not match:
            return ""
        return match.group(1)

    @classmethod
    def get_leg_with_fix(cls, waypoint_text, fix, location):
        match = RALLY_LEG_WITH_FIX_RE.match(waypoint_text)
        if not match:
            return None
        leg_type = match.group(2)
        if leg_type == "START":
            if cls.start_location:
                status("Trying to create second start leg")
                return None
            cls.start_location = location
            cls.start_fix = fix
            cls.total_taxi_time = Time(0)
            cls.taxi_segments = []
            return StartLeg(waypoint_text, fix, location)
        if leg_type == "TIMING":
            return TimingLeg(waypoint_text, fix, location)
        error("Unhandled Rally Leg type " + leg_type)
        return None


class StartLeg(RallyLeg):
    def __init__(self, fix_text, fix, location):
        RallyLeg.__init__(self, "Start", fix, location, EngineConfig.TAXI)

    def fix_name(self):
        return self.fix + "|Start"


class TimingLeg(RallyLeg):
    def __init__(self, fix_text, fix, location):
        RallyLeg.__init__(self, "Timing", fix, location, EngineConfig.CRUISE)
        self.stop_flight_timing = True

    def fix_name(self):
        return self.fix + "|Timing"


RALLY_LEG_NO_FIX_RE = re.compile("TAXI|RUNUP|TAKEOFF|CLIMB|PATTERN|LEFT|RIGHT", FLAGS)


class RallyLegWithoutFix(RallyLeg):
    def set_previous(self, previous):
        if self.set_location_from_previous() and previous:
            self.location = previous.location
        RallyLeg.set_previous(self, previous)

    def set_location_from_previous(self):
        return False

    @staticmethod
    def is_rally_leg_without_fix(fix):
        bar_position = fix.find("|")
        first_part = fix if bar_position < 0 else fix[:bar_position]
        return RALLY_LEG_NO_FIX_RE.search(first_part) is not None

    @classmethod
    def get_leg_no_fix(cls, waypoint_text):
        bar_position = waypoint_text.find("|")
        first_part = waypoint_text if bar_position < 0 else waypoint_text[:bar_position]
        first_part = first_part.upper()
        match = RALLY_LEG_NO_FIX_RE.search(first_part)
        if not match:
            return None
        leg_type = match.group(0)
        if leg_type == "TAXI":
            return TaxiLeg(waypoint_text)
        if leg_type == "RUNUP":
            return RunupLeg(waypoint_text)
        if leg_type == "TAKEOFF":
            if not cls.start_location:
                status("Trying to create a Takeoff leg without start leg")
                return None
            return TakeoffLeg(waypoint_text)
        if leg_type == "CLIMB":
            return ClimbLeg(waypoint_text)
        if leg_type == "PATTERN":
            return PatternLeg(waypoint_text)
        if leg_type == "LEFT" or leg_type == "RIGHT":
            return TurnLeg(waypoint_text, leg_type == "RIGHT")
        error("Unhandled Rally Leg type " + leg_type)
        return None


# TAXI[|<time>]  e.g. TAXI|2:30
TAXI_LEG_RE = re.compile(r"^TAXI(?:\|([0-9][0-9]?(?::[0-5][0-9])?))?$", FLAGS)


class TaxiLeg(RallyLegWithoutFix):
    def __init__(self, fix_text):
        match = TAXI_LEG_RE.match(fix_text)
        RallyLegWithoutFix.__init__(self, "Taxi", "", GeoLocation(-1, -1), EngineConfig.TAXI)
        taxi_time_string = "5:00"
        if match.group(1):
            taxi_time_string = match.group(1)
        self.estimated_time_enroute = Time(taxi_time_string)

    def set_location_from_previous(self):
        return True

    def fix_name(self):
        return "Taxi|" + str(self.estimated_time_enroute)


# RUNUP[|<time>]  e.g. RUNUP|0:30
RUNUP_LEG_RE = re.compile(r"^RUNUP(?:\|([0-9][0-9]?(?::[0-5][0-9])?))?$", FLAGS)


class RunupLeg(RallyLegWithoutFix):
    def __init__(self, fix_text):
        match = RUNUP_LEG_RE.match(fix_text)
        RallyLegWithoutFix.__init__(self, "Runup", "", GeoLocation(-1, -1), EngineConfig.RUNUP)
        runup_time_string = "30"
        if match.group(1):
            runup_time_string = match.group(1)
        self.estimated_time_enroute = Time(runup_time_string)

    def set_location_from_previous(self):
        return True

    def fix_name(self):
        return "Runup|" + str(self.estimated_time_enroute)


# TAKEOFF[|<time>][|<bearing>|<distance>]  e.g. TAKEOFF|2:00|270@3.5
TAKEOFF_LEG_RE = re.compile(
    r"^TAKEOFF(?:\|([0-9][0-9]?(?::[0-5][0-9])?))?(?:\|([0-9]{1,2}|[0-2][0-9][0-9]|3[0-5][0-9]|360)"
    r"(?:@)(\d{1,2}(?:\.\d{1,4})?))?$", FLAGS)


class TakeoffLeg(RallyLegWithoutFix):
    def __init__(self, fix_text):
        match = TAKEOFF_LEG_RE.match(fix_text)
        bearing_from_start = 0
        distance_from_start = 0
        takeoff_end_location = RallyLeg.start_location
        if match and match.group(2) and match.group(3):
            bearing_from_start = int(match.group(2)) % 360
            distance_from_start = float(match.group(3))
            takeoff_end_location = RallyLeg.start_location.location_from(bearing_from_start, distance_from_start)
        RallyLegWithoutFix.__init__(self, "Takeoff", "", takeoff_end_location, EngineConfig.TAKEOFF)
        self.bearing_from_start = bearing_from_start
        self.distance_from_start = distance_from_start
        takeoff_time_string = "2:00"
        if match.group(1):
            takeoff_time_string = match.group(1)
        self.estimated_time_enroute = Time(takeoff_time_string)
        self.start_flight_timing = True

    def fix_name(self):
        result = "Takeoff"
        if self.estimated_time_enroute.seconds() != 120:
            result += "|" + str(self.estimated_time_enroute)
        if self.distance_from_start:
            result += "|" + str(self.bearing_from_start) + "@" + str(self.distance_from_start)
        return result


# CLIMB|<alt>|<time>  e.g. CLIMB|5000|7:00
CLIMB_LEG_RE = re.compile(r"^CLIMB(?:\|)(\d{3,5})(?:\|([0-9][0-9]?(?::[0-5][0-9])?))$", FLAGS)


class ClimbLeg(RallyLegWithoutFix):
    def __init__(self, fix_text):
        match = CLIMB_LEG_RE.match(fix_text)
        altitude = 5500
        if match and match.group(1):
            altitude = match.group(1)
        RallyLegWithoutFix.__init__(self, "Climb", str(altitude) + "\"", None, EngineConfig.CLIMB)
        time_to_climb = "8:00"
        if match and match.group(2):
            time_to_climb = match.group(2)
        self.altitude = altitude
        self.climb_time = self.estimated_time_enroute = Time(time_to_climb)

    def set_location_from_previous(self):
        return True

    def fix_name(self):
        return "Climb|" + str(self.altitude) + "|" + str(self.estimated_time_enroute)


# PATTERN|<time>  e.g. PATTERN|0:30
PATTERN_LEG_RE = re.compile(r"^PATTERN(?:\|([0-9][0-9]?(?::[0-5][0-9])?))$", FLAGS)


class PatternLeg(RallyLegWithoutFix):
    def __init__(self, fix_text):
        RallyLegWithoutFix.__init__(self, "Pattern", "", None, EngineConfig.PATTERN)
        match = PATTERN_LEG_RE.match(fix_text)
        self.estimated_time_enroute = Time(match.group(1))

    def set_location_from_previous(self):
        return True

    def fix_name(self):
        return "Pattern|" + str(self.estimated_time_enroute)


# {LEFT,RIGHT}[|+<extra_turns>]  e.g. LEFT|2
TURN_LEG_RE = re.compile(r"^(LEFT|RIGHT)(?:\|\+(\d))?$", FLAGS)


class TurnLeg(RallyLegWithoutFix):
    def __init__(self, fix_text, is_right_turn):
        match = TURN_LEG_RE.match(fix_text)
        direction = "Left"
        if match and match.group(1):
            direction = "Left" if match.group(1).upper() == "LEFT" else "Right"
        RallyLegWithoutFix.__init__(self, direction, "", GeoLocation(-1, -1), EngineConfig.CRUISE)
        self.extra_turns = int(match.group(2)) if (match and match.group(2)) else 0

    def fix_name(self):
        result = self.type
        if self.extra_turns:
            result += "|+" + str(self.extra_turns)
        return result


LEG_MODIFIER = re.compile(r"(360|3[0-5][0-9]|[0-2][0-9]{2}|[0-9]{1,2})@([0-9]{1,3})|([1-9][0-9]{1,2}|0)kts", FLAGS)
ROUTE_SPLIT = re.compile(" +")


class FlightPlan:
    def __init__(self, name, route):
        self._name = name
        self._route = route
        self._first_leg = None
        self._last_leg = None
        self._leg_count = 0
        self._default_wind_direction = 0
        self._default_wind_speed = 0
        self._true_airspeed_override = 0
        self._time_to_gate = None
        self._estimated_time_enroute = None
        self._total_fuel = 0
        self._total_time = Time()
        self._gate_time = Time()
        RallyLeg.reset()

    def append_leg(self, leg):
        if not self._first_leg:
            self._first_leg = leg
        if self._last_leg:
            self._last_leg.set_next(leg)
        leg.set_previous(self._last_leg)
        leg.set_next(None)
        if self._true_airspeed_override:
            leg.set_true_airspeed(self._true_airspeed_override)
            self.clear_true_airspeed_override()
        if self._default_wind_speed:
            leg.set_wind(self._default_wind_direction, self._default_wind_speed)
        self._last_leg = leg
        self._leg_count += 1

    def set_default_wind(self, wind_direction, wind_speed):
        self._default_wind_direction = wind_direction
        self._default_wind_speed = wind_speed

    def clear_true_airspeed_override(self):
        self._true_airspeed_override = 0

    def set_true_airspeed_override(self, true_airspeed):
        self._true_airspeed_override = true_airspeed

    def is_leg_modifier(self, fix):
        return LEG_MODIFIER.search(fix) is not None

    def process_leg_modifier(self, fix):
        match = LEG_MODIFIER.search(fix)
        if match:
            if match.group(1) and match.group(2):
                wind_direction = int(match.group(1)) % 360
                wind_speed = int(match.group(2))
                self.set_default_wind(wind_direction, wind_speed)
            elif match.group(3):
                self.set_true_airspeed_override(int(match.group(3)))

    def resolve_waypoint(self, waypoint_text):
        if self.is_leg_modifier(waypoint_text):
            self.process_leg_modifier(waypoint_text)
        elif RallyLegWithoutFix.is_rally_leg_without_fix(waypoint_text):
            rally_leg = RallyLegWithoutFix.get_leg_no_fix(waypoint_text)
            if rally_leg:
                self.append_leg(rally_leg)
        else:
            fix_name = RallyLeg.fix_needed(waypoint_text)
            is_rally_waypoint = False
            if fix_name:
                is_rally_waypoint = True
            else:
                fix_name = waypoint_text
            waypoint = user_waypoints.find(fix_name)
            if not waypoint:
                waypoint = faa_waypoints.find(fix_name)
            if not waypoint:
                error("Couldn't find waypoint \"" + waypoint_text + "\"")
                return
            location = GeoLocation(waypoint["latitude"], waypoint["longitude"])
            if is_rally_waypoint:
                self.append_leg(RallyLeg.get_leg_with_fix(waypoint_text, fix_name, location))
            else:
                self.append_leg(Leg(waypoint["name"], location))

    def parse_route(self):
        waypoints_to_lookup = ROUTE_SPLIT.split(self._route)
        prior_waypoint = ""
        n = len(waypoints_to_lookup)
        for waypoint_index in range(n):
            current_waypoint = waypoints_to_lookup[waypoint_index].upper()
            if faa_airways.is_airway(current_waypoint) and waypoint_index + 1 < n:
                exit_waypoint_fix = waypoints_to_lookup[waypoint_index + 1]
                airway_fixes = faa_airways.resolve_airway(current_waypoint, prior_waypoint, exit_waypoint_fix)
                # skip the entry and exit fixes: the prior and next words handle them
                for airway_fix_index in range(1, len(airway_fixes) - 1):
                    self.resolve_waypoint(airway_fixes[airway_fix_index])
            else:
                self.resolve_waypoint(current_waypoint)
            prior_waypoint = current_waypoint

    def calculate(self):
        if not self._first_leg:
            return
        have_start_timing = False
        have_stop_timing = False
        leg = self._first_leg
        while leg:
            leg.calculate()
            if leg.start_flight_timing:
                if have_start_timing:
                    status("Have duplicate Start timing leg in row " + str(leg))
                have_start_timing = True
            if leg.stop_flight_timing:
                if have_stop_timing:
                    status("Have duplicate Timing leg in row " + str(leg))
                have_stop_timing = True
            leg = leg.next_leg()
        if not have_start_timing:
            self._first_leg.start_flight_timing = True
        if not have_stop_timing:
            self._last_leg.stop_flight_timing = True

        leg = self._first_leg
        while leg:
            leg.update_forward()
            leg = leg.next_leg()
        leg = self._last_leg
        while leg:
            leg.update_backward()
            leg = leg.previous_leg()
        leg = self._first_leg
        while leg:
            if leg.start_flight_timing:
                self._gate_time = leg.est_time_remaining
            leg = leg.next_leg()
        self._total_time = self._first_leg.est_time_remaining

    def resolved_route(self):
        result = ""
        last_wind_direction = 0
        last_wind_speed = 0
        leg_index = 0
        leg = self._first_leg
        while leg:
            if leg_index:
                result = result + " "
            if not leg.is_same_wind(last_wind_direction, last_wind_speed):
                result = result + leg.wind_to_string() + " "
                last_wind_direction = leg.wind_direction
                last_wind_speed = leg.wind_speed
            if not leg.is_standard_true_airspeed():
                result = result + leg.true_airspeed_to_string() + " "
            result = result + str(leg)
            leg = leg.next_leg()
            leg_index += 1
        return result

    def name(self):
        return self._name

    def total_time(self):
        return self._total_time

    def gate_time(self):
        return self._gate_time


EngineConfig.append_config("Taxi", 2, 0)
EngineConfig.append_config("Runup", 8, 0)
EngineConfig.append_config("Takeoff", 27, 105)
EngineConfig.append_config("Climb", 22, 125)
EngineConfig.append_config("Cruise", 15, 142)
EngineConfig.append_config("Pattern", 11, 95)


class ExpectedFlightPlan:
    def __init__(self, name, route, expected_route, expected_total_time, expected_gate_time):
        self._name = name
        self._route = route
        self._expected_route = expected_route
        self._expected_total_time = expected_total_time
        self._expected_gate_time = expected_gate_time

    def reset(self):
        self._flight_plan = FlightPlan(self._name, self._route)

    def resolve_route(self):
        self._flight_plan.parse_route()

    def calculate(self):
        self._flight_plan.calculate()

    def check_expectations(self):
        plan = self._flight_plan
        if self._expected_route:
            computed_route = plan.resolved_route()
            if self._expected_route != computed_route:
                error("Flight plan " + plan.name() + " route different than expected (\"" +
                      self._expected_route + "\"), got (\"" + computed_route + "\")")
        if self._expected_total_time:
            computed = plan.total_time()
            if abs(Time.difference_between(self._expected_total_time, computed).seconds()) > 5:
                error("Flight plan " + plan.name() + " total time different than expected (" +
                      str(self._expected_total_time) + "), got (" + str(computed) + ")")
        if self._expected_gate_time:
            computed = plan.gate_time()
            if abs(Time.difference_between(self._expected_gate_time, computed).seconds()) > 5:
                error("Flight plan " + plan.name() + " gate time different than expected (" +
                      str(self._expected_gate_time) + "), got (" + str(computed) + ")")


def setup_user_waypoints():
    user_waypoints.clear()
    for args in USER_WAYPOINTS:
        user_waypoints.update(*args)


USER_WAYPOINTS = [
    ("Oilcamp", "Oil storage in the middle of no where", "36.68471", "-120.50277"),
    ("I5.Westshields", "I5 & West Shields", "36.77774", "-120.72426"),
    ("I5.165", "Intersection of I5 and CA165", "36.93022", "-120.84068"),
    ("I5.VOLTA", "I5 & Volta Road", "37.01419", "-120.92878"),
    ("PT.ALPHA", "Intersection of I5 and CA152", "37.05665", "-120.96990"),
    ("Jellysferry", "Jelly's Ferry bridge across Sacramento River", "N40 19.037", "W122 11.359"),
    ("Howie", "RDD Timing Point", "N40 21.893", "W122 13.042"),
    ("Hale", "2014 Leg 1 Timing", "N39 33.621", "W119 14.438"),
    ("Winnie", "2014 Leg 2 Timing", "N40 50.499", "W114 12.595"),
    ("WindRiver", "2014 Leg 3 Timing", "N42 43.733", "W108 38.800"),
    ("Buff", "2014 Leg 4 Timing", "N43 59.455", "W103 16.171"),
    ("Omega", "2014 Leg 5 Timing", "N44 53.388", "W95 38.935"),
    ("Paul", "2014 Leg 6 Timing", "N43 22.027", "W89 37.111"),
    ("MicrowaveSt", "2014 Microwave Station", "N40 24.89", "W117 12.37"),
    ("RanchTower", "2014 Ranch/Tower", "N41 6.16", "W115 5.43"),
    ("FremontIsland", "2014 Fremont Island", "N41 10.49", "W112 20.64"),
    ("Tremonton", "2014 Tremonton", "N41 42.86", "W112 11.05"),
    ("RandomPoint", "2014 Random Point", "N42", "W111 03"),
    ("Farson", "2014 Farson", "N42 6.40", "W109 26.95"),
    ("Midwest", "2014 Midwest", "N43 24.49", "W109 16.68"),
    ("Bill", "2014 Bill", "N43 13.96", "W105 15.60"),
    ("MMNHS", "2014 MMNHS", "N43 52.67", "W101 57.65"),
    ("Tracks", "2014 Tracks", "N44 21", "W100 22"),
    ("Towers", "2014 Towers", "N43 34.25", "W92 25.64"),
    ("IsletonBridge", "Isleton Bridge", "N38 10.32", "W121 35.62"),
    ("Mystery15", "2015 Mystery", "N38 46.22", "W122 34.25"),
    ("Paskenta", "Paskenta Town", "N39 53.13", "W122 32.36"),
    ("Bonanza", "Bonanza Town", "N42 12.15", "W121 24.53"),
    ("Silverlake", "Silverlake", "N43 07.41", "W121 03.74"),
    ("Millican", "Bend Timing Start", "N43 52.75", "W120 55.13"),
    ("Goering", "Bend Timing", "N44 05.751", "W120 56.834"),
    ("Constantia2", "Our Constantia Wpt", "N39 56.068", "W120 0.831"),
    ("Hallelujah2", "Reno Timing", "N39 46.509", "W120 2.336"),
    ("Redding.Pond", "Pond 6nm North of KRDD", "N40 36", "W122 17"),
    ("Thunderhill", "Thunder Hill Race Track", "N39 32.36", "W122 19.83"),
    ("CascadeHighway", "Cascade Wonderland Highway", "N40 46.63", "W122 19.12"),
    ("Eagleville", "Eagleville closed airport", "N41 18.73", "W120 3.00"),
    ("DuckLakePass", "Saddle near Duck Lake", "N41 3.00", "W120 3.00"),
]


def load_data():
    """the FAA waypoints and airways, and the expected plans"""
    global _faa_waypoints, _faa_airways, faa_waypoints, faa_airways
    with gzip.open(os.path.join(DATA, 'waypoints.json.gz'), 'rt', encoding='utf-8') as f:
        _faa_waypoints = json.load(f)
    with open(os.path.join(DATA, 'airways.json'), encoding='utf-8') as f:
        _faa_airways = json.load(f)
    faa_waypoints = FaaWaypoints()
    faa_airways = FaaAirways()
    with open(os.path.join(DATA, 'expectations.json'), encoding='utf-8') as f:
        plans = json.load(f)
    return [ExpectedFlightPlan(p['name'], p['route'], p['expected_route'], Time(p['expected_total']),
                               Time(p['expected_gate']) if p['expected_gate'] is not None else None)
            for p in plans]


def run_one_iteration(expected_flight_plans):
    for _ in range(5):
        setup_user_waypoints()
        for flight_plan in expected_flight_plans:
            flight_plan.reset()
            flight_plan.resolve_route()
    return expected_flight_plans


def check(expected_flight_plans):
    for flight_plan in expected_flight_plans:
        flight_plan.calculate()
        flight_plan.check_expectations()


def bench(loops, expected_flight_plans):
    t = pyperf.perf_counter()
    for _ in range(loops):
        result = run_one_iteration(expected_flight_plans)
        check(result)
    return pyperf.perf_counter() - t


if __name__ == "__main__":
    runner = pyperf.Runner()
    runner.metadata['description'] = 'JetStream 3 FlightPlanner: flight routes parsed by regexps'
    runner.bench_time_func('flight_planner', bench, load_data())
