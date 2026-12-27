#!/usr/bin/env python

"""
    Satellite Data Visualizer for Python
    ---------------------------------------------------------------------------

    Copyright (c) 2015-2026 Martin F. Falatic

    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.

    ---------------------------------------------------------------------------
    Author: Martin Falatic, 2015-10-15
    Based on code by user /u/chknoodle_aggie 2015-08-14 as posted in
    https://www.reddit.com/radius/Python/comments/3gwzjr/using_pyephem_i_just_plotted_every_tleinfo/

    More about GP data and TLE:
    https://celestrak.org/NORAD/documentation/gp-data-formats.php
    https://en.wikipedia.org/wiki/Two-line_element_set
    http://spaceflight.nasa.gov/realdata/sightings/SSapplications/Post/JavaSSOP/SSOP_Help/tle_def.html

"""

import csv
import errno
import heapq
import http.client
import io
import json
import math
import os
import os.path
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import warnings
import webbrowser
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.request import Request, urlopen

import ephem
import matplotlib as mpl
import matplotlib.pyplot
import numpy as np
from configobj import ConfigObj
from matplotlib.colors import to_rgb
from matplotlib.markers import MarkerStyle
from matplotlib.widgets import CheckButtons, RadioButtons, TextBox

GEOCODING_URL = 'https://geocoding-api.open-meteo.com/v1/search'
GEOCODING_TIMEOUT_S = 15
SATELLITE_SITES = {
    'N2YO': 'https://www.n2yo.com/?s={}',
    'Heavens-Above': 'https://www.heavens-above.com/satinfo.aspx?satid={}',
    'Satcat.com': 'https://www.satcat.com/sats/{}',
}
# CelesTrak checks for new data every 2 hours, refuses repeat downloads in between,
# and firewalls clients that accumulate too many errors
CACHE_MAX_AGE_S = 2 * 60 * 60
DOWNLOAD_TIMEOUT_S = 60
MAX_SEARCH_MATCHES = 20  # More than this would overflow the tracking list
MAX_SUGGESTIONS = 8
COMPASS_POINTS = ('N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
                  'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW')


def mkdir_checked(path):
    try:
        os.makedirs(path)
    except OSError as exception:
        if exception.errno != errno.EEXIST:
            raise


def sanitize_filename(name):
    ok_chars = list(r"""._' ,;[](){}!@#%^&""")
    return "".join(c for c in name if c.isalnum() or c in ok_chars).rstrip()


def format_catalog_number(number):
    ''' Normalize so the same object matches across TLE and GP sources '''
    number = number.strip().upper()
    # TLEs can use "Alpha-5" for 6-digit numbers, e.g., A0663 is 100663 (I and O aren't used)
    if re.fullmatch('[A-HJ-NP-Z][0-9]{4}', number):
        number = str('ABCDEFGHJKLMNPQRSTUVWXYZ'.index(number[0]) + 10) + number[1:]
    return number.zfill(5)


def is_placeholder_number(number):
    ''' Check for made-up or temporary numbers given to objects that aren't identified '''
    if not number.isdecimal():
        return True
    # The official catalog went from 69999 to 100000, and 270000 to 339999 are for unidentified objects
    return 70000 <= int(number) <= 99999 or 270000 <= int(number) <= 339999


def friendly_position(alt, az):
    ''' Describe where to look, given degrees, e.g., "78.2\N{DEGREE SIGN} NNW" '''
    point = COMPASS_POINTS[round(az / 22.5) % len(COMPASS_POINTS)]
    return '{:.1f}\N{DEGREE SIGN} {}'.format(alt, point)


def friendly_age(days):
    ''' Describe an age briefly, e.g., "0.4d", "35d" or "5.5y" '''
    if abs(days) < 10:
        return '{:.1f}d'.format(days)
    if abs(days) < 365:
        return '{:.0f}d'.format(days)
    return '{:.1f}y'.format(days / 365.25)


def contrasting_color(color):
    ''' Choose black or white, whichever shows up better on a color '''
    red, green, blue = to_rgb(color)
    return 'black' if 0.299 * red + 0.587 * green + 0.114 * blue > 0.5 else 'white'


def parse_tle(text):
    ''' Parse TLE data (with or without name lines) into a list of satellites '''
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    sats = []
    name = ''
    idx = 0
    while idx < len(lines):
        line1 = lines[idx]
        line2 = lines[idx + 1] if idx + 1 < len(lines) else ''
        if not (line1.startswith('1 ') and line2.startswith('2 ')):
            name = line1[2:] if line1.startswith('0 ') else line1
            idx += 1
            continue
        number = format_catalog_number(line1[2:7])
        try:
            body = ephem.readtle(name.strip() or number, line1, line2)
        except ValueError as e:
            print("Error: skipping invalid TLE ({})".format(e))
            print("       " + name)
            print("       " + line1)
            print("       " + line2)
            print()
        else:
            sats.append({
                'name': body.name,
                'number': number,
                'designator': line1[9:17].strip(),
                'body': body,
            })
        name = ''
        idx += 2
    return sats


def parse_gp_csv(text):
    ''' Parse GP data (CSV with CCSDS OMM keywords) into a list of satellites '''
    sats = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            # PyEphem has no GP reader, so set the fields that readtle() would.
            body = ephem.EarthSatellite()
            body.name = row['OBJECT_NAME']
            body._epoch = ephem.Date(row['EPOCH'].replace('-', '/').replace('T', ' '))
            body._n = float(row['MEAN_MOTION'])
            body._e = float(row['ECCENTRICITY'])
            body._inc = float(row['INCLINATION'])
            body._raan = float(row['RA_OF_ASC_NODE'])
            body._ap = float(row['ARG_OF_PERICENTER'])
            body._M = float(row['MEAN_ANOMALY'])
            body._decay = float(row['MEAN_MOTION_DOT'])
            body._drag = float(row['BSTAR'])
            body._orbit = int(row['REV_AT_EPOCH'])
            sats.append({
                'name': body.name,
                'number': format_catalog_number(row['NORAD_CAT_ID']),
                'designator': row['OBJECT_ID'],
                'body': body,
            })
        except KeyError as e:
            print("Error: not GP data, missing column {}".format(e))
            return []
        except (AttributeError, TypeError, ValueError) as e:
            print("Error: skipping invalid GP record ({}): {}".format(e, row))
    return sats


PARSERS = {'tle': parse_tle, 'csv': parse_gp_csv}


def parse_data(data, data_format):
    ''' Parse raw file contents, unzipping if necessary '''
    if zipfile.is_zipfile(io.BytesIO(data)):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zip_data:
                data = zip_data.read(zip_data.namelist()[0])
        except (IndexError, RuntimeError, zipfile.BadZipFile) as e:
            print("Error: Failed to unzip data ({})".format(e))
            return []
    return PARSERS[data_format](data.decode('utf-8', errors='replace'))


class SatSearchBox(object):
    ''' Text box with a list of suggestions, for choosing satellites '''
    LEFT, BOTTOM, WIDTH, HEIGHT, ROW_HEIGHT = 0.66, 0.93, 0.25, 0.035, 0.03

    def __init__(self, fig, find_sats, suggest_sats, track_sats):
        self.find_sats = find_sats
        self.suggest_sats = suggest_sats
        self.track_sats = track_sats  # Returns how many were newly tracked
        self.suggestions = []
        self.selected = None
        self.last_text = ''

        self.box_ax = fig.add_axes((self.LEFT, self.BOTTOM, self.WIDTH, self.HEIGHT))
        self.box = TextBox(self.box_ax, 'Find satellite: ')
        self.status = self.box_ax.text(
            0.0, -0.25, 'Name or catalog number, then Enter',
            transform=self.box_ax.transAxes, verticalalignment='top')
        self.list_ax = fig.add_axes(
            (self.LEFT, self.BOTTOM - self.ROW_HEIGHT, self.WIDTH, self.ROW_HEIGHT),
            zorder=10, visible=False, xticks=[], yticks=[])

        # Connected after the TextBox's own handlers, so these run second
        self.box.on_text_change(self._on_change)
        self.box.on_submit(self._on_submit)
        fig.canvas.mpl_connect('key_press_event', self._on_key)
        fig.canvas.mpl_connect('button_press_event', self._on_click)

    def _set_text(self, text):
        ''' Set the text without the submit event that set_val() would send '''
        self.box.eventson = False
        self.box.cursor_index = len(text)
        self.box.set_val(text)
        self.box.eventson = True
        self.box.cursor.set_visible(self.box.capturekeystrokes)
        self.last_text = text

    def _show_suggestions(self, sats, selected=None):
        self.suggestions = sats
        self.selected = selected
        self.list_ax.set_visible(bool(sats))
        for artist in list(self.list_ax.texts) + list(self.list_ax.patches):
            artist.remove()
        if not sats:
            return
        height = self.ROW_HEIGHT * len(sats)
        self.list_ax.set_position([self.LEFT, self.BOTTOM - height, self.WIDTH, height])
        self.list_ax.set(xlim=(0, 1), ylim=(len(sats), 0))
        if selected is not None:
            self.list_ax.axhspan(selected, selected + 1, color='#cce4ff')
        for row, sat in enumerate(sats):
            self.list_ax.text(
                0.02, row + 0.5, '{} [{}]'.format(sat['name'], sat['number']),
                verticalalignment='center', parse_math=False, clip_on=True)

    def _track(self, sats):
        added = self.track_sats(sats)
        self.status.set_text('{} found, {} added'.format(len(sats), added))
        self._set_text('')
        self._show_suggestions([])

    def _on_change(self, text):
        if text != self.last_text:  # Also called for keys that don't change the text
            self.last_text = text
            self._show_suggestions(self.suggest_sats(text))

    def _on_submit(self, text):
        # TextBox also submits when focus is lost, but only Enter should search
        if not self.box.capturekeystrokes or not text.strip():
            return
        if self.selected is not None:
            self._track([self.suggestions[self.selected]])
            return
        matches = self.find_sats(text)
        if matches and len(matches) <= MAX_SEARCH_MATCHES:
            self._track(matches)
            return
        self._show_suggestions([])
        if matches:
            self.status.set_text('{} matches, please be more specific'.format(len(matches)))
        else:
            self.status.set_text('No matches')

    def _on_key(self, event):
        if not self.box.capturekeystrokes or not self.suggestions:
            return
        count = len(self.suggestions)
        if event.key == 'down':
            self._show_suggestions(self.suggestions, 0 if self.selected is None else (self.selected + 1) % count)
        elif event.key == 'up':
            self._show_suggestions(self.suggestions, ((self.selected or 0) - 1) % count)
        elif event.key == 'tab':
            self._set_text(self.suggestions[self.selected or 0]['name'])
            self._show_suggestions(self.suggest_sats(self.last_text))
        elif event.key == 'escape':
            self._show_suggestions([])

    def _on_click(self, event):
        if event.inaxes is self.list_ax:
            row = int(event.ydata)
            if event.button == 1 and 0 <= row < len(self.suggestions):
                self._track([self.suggestions[row]])
        elif event.inaxes is self.box_ax:
            self._show_suggestions(self.suggest_sats(self.box.text))
        else:
            self._show_suggestions([])


class SatDataViz(object):
    def __init__(self, win_label=None, config_file=None):
        if win_label:
            self.win_label = win_label
        else:
            self.win_label = "Satellite Data Visualizer for Python"
        print(self.win_label)
        print()
        self.click_wait_s = 0.10
        self.data_dir = "tledata"
        self.savedsats = []
        self.sources = []
        self.search_box: Any = None
        self.site_buttons: Any = None
        self.list_text = None  # The tracking list as last drawn, and the satellites in it
        self.list_sats = []
        self.curr_time = 0.0
        self.curr_date = datetime.now(timezone.utc)
        self.home = ephem.Observer()
        self.latitude = 0.0
        self.longitude = 0.0
        self.location = ''
        self.friendly_location = ''
        self.elevation = 0.0
        mkdir_checked(self.data_dir)
        # Config file defaults
        self.secs_per_step = 0
        self.default_location = "San Francisco, CA, USA"
        self.color_outline = "#808080"
        self.color_alpha = 0.75
        self.color_tracked = "#ffbf00"
        self.user_agent = "Mozilla/5.0"
        self.window_size = [1700, 1000]
        self.update_pause_ms = 20
        self.mpl_backend = 'TkAgg'
        if config_file:
            self.config_file = config_file
        else:
            self.config_file = 'config.ini'
        self._load_config()
        print("Selected the '{}' backend for MatPlotLib".format(self.mpl_backend))
        print()
        mpl.use(self.mpl_backend)  # Must happen before pyplot import!
        self.plt = matplotlib.pyplot

    def _load_config(self, config_file=None):
        if not config_file:
            config_file = self.config_file
        self.config: Any = ConfigObj(config_file, encoding='UTF8')
        self.secs_per_step = self._verify_config_item(
            self.secs_per_step, 'secs_per_step', int)
        self.default_location = self._verify_config_item(
            self.default_location, 'default_location', str)
        self.color_outline = self._verify_config_item(
            self.color_outline, 'color_outline', str)
        self.color_alpha = self._verify_config_item(
            self.color_alpha, 'color_alpha', float)
        self.color_tracked = self._verify_config_item(
            self.color_tracked, 'color_tracked', str)
        self.user_agent = self._verify_config_item(
            self.user_agent, 'user_agent', str)
        self.window_size = self._verify_config_item(
            self.window_size, 'window_size', list)
        self.update_pause_ms = self._verify_config_item(
            self.update_pause_ms, 'update_pause_ms', int)
        self.mpl_backend = self._verify_config_item(
            self.mpl_backend, 'mpl_backend', str)

    def _verify_config_item(self, default, item_name, item_type):
        try:
            rval = item_type(self.config['main'][item_name])
        except KeyError:
            print("Config item '{:s}' not found, using default value ({})".format(
                item_name, default))
            rval = self.config['main'][item_name] = default
        except ValueError:
            print("Config item '{:s}' malformed, using default value ({})".format(
                item_name, default))
            rval = self.config['main'][item_name] = default
        return rval

    def save_config(self, config_file=None):
        if config_file:
            self.config.filename = config_file
        # self.config.unrepr = True
        self.config.write()

    def load_source(self, source):
        ''' Get satellites from a data source, downloading only if the cache is stale '''
        data_format = source.get('format', 'tle').lower()
        if data_format not in PARSERS:
            print("Error: unknown format '{}' (expected one of: {}), skipping".format(
                data_format, ', '.join(sorted(PARSERS))))
            return []
        cache_file = os.path.join(self.data_dir, sanitize_filename(source['file']))
        cached_sats = []
        if os.path.isfile(cache_file):
            with open(cache_file, 'rb') as f:
                cached_sats = parse_data(f.read(), data_format)
        if cached_sats:
            cache_age = time.time() - os.path.getmtime(cache_file)
            if 0 <= cache_age < CACHE_MAX_AGE_S:
                print('Using recently checked data in {}'.format(cache_file))
                return cached_sats

        print('Downloading {}'.format(source['url']))
        server_replied = True
        try:
            req = Request(source['url'], headers={'User-Agent': self.user_agent})
            with urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as response:
                data = response.read()
        except urllib.error.HTTPError as e:
            print("Error: Failed to download data ({})".format(e))
        except (OSError, http.client.HTTPException) as e:
            print("Error: Failed to reach site ({})".format(e))
            server_replied = False
        else:
            # Dead sites can return a web page, so only cache data that parses
            sats = parse_data(data, data_format)
            if sats:
                temp_file = cache_file + '.tmp'
                with open(temp_file, 'wb') as f:
                    f.write(data)
                os.replace(temp_file, cache_file)
                return sats
            print("Error: Download contains no usable {} data".format(data_format))

        if not cached_sats:
            print('No cached data for this source, skipping')
            return []
        print('Using existing data in {}'.format(cache_file))
        if server_replied:
            os.utime(cache_file)  # Don't ask again until the cache is stale
        return cached_sats

    def process_sources(self):
        ''' Load every source, merging objects that appear in more than one '''
        self.sources = []
        sats_by_number = {}
        for section in self.config.sections:
            if not section.startswith('source '):
                continue
            source = self.config[section]
            print("Processing {}".format(source['name']))
            sats = self.load_source(source)
            source_num = section.split(' ', 1)[1]
            self.sources.append({
                'num': source_num,
                'name': source['name'],
                'color': source['color'],
                'count': len(sats),
                'show': source.get('show', 'yes').lower() not in ('no', 'false', 'off', '0'),
            })
            for sat in sats:
                # What to show for the satellite when this is its last visible source
                listing = {
                    'source_num': source_num,
                    'name': sat['name'],
                    'designator': sat['designator'],
                    'color': source['color'],
                }
                known = sats_by_number.setdefault(sat['number'], {
                    'number': sat['number'],
                    'body': sat['body'],
                    'listings': {},
                    'picked': False,
                    'hidden': False,
                    'has_position': False,
                })
                known['listings'][source_num] = listing
                known.update(listing)
                # The newest elements set the position, whichever source they're from
                if sat['body']._epoch >= known['body']._epoch:
                    known['body'] = sat['body']
            print('{} satellites loaded'.format(len(sats)))
            print()
        self.savedsats = list(sats_by_number.values())
        print('{} unique satellites'.format(len(self.savedsats)))

    def _parse_coords(self, coords):
        coord_parts = [s.strip() for s in coords.split(',')]
        coord_parts_parsed = []
        test_ephem = ephem.Observer()
        if 2 <= len(coord_parts) <= 3:
            for idx, part in enumerate(coord_parts):
                try:
                    # PyEphem only accepts signed values, not compass directions
                    direction = part[-1:].upper()
                    if idx < 2 and direction in ('NS', 'EW')[idx] and direction:
                        part = part[:-1].strip()
                        if direction in 'SW':
                            part = '-' + part
                    if idx == 0:
                        test_ephem.lat = str(part)  # pylint: disable=assigning-non-slot
                    elif idx == 1:
                        test_ephem.lon = str(part)  # pylint: disable=assigning-non-slot
                    elif idx == 2:
                        test_ephem.elevation = float(part)  # pylint: disable=assigning-non-slot
                except ValueError:
                    return None
                coord_parts_parsed.append(part)
        if len(coord_parts) == 2:
            coord_parts_parsed.append(0.0)  # Default elevation
        return coord_parts_parsed

    def find_place(self, name):
        ''' Get the full name and coordinates of a place, looking it up only once '''
        cache_file = os.path.join(self.data_dir, 'places.json')
        try:
            with open(cache_file, encoding='utf-8') as f:
                places = json.load(f)
        except (OSError, ValueError):
            places = {}
        key = ' '.join(name.split()).casefold()
        if key in places:
            return places[key]

        print('Looking up "{}"'.format(name))
        query = urllib.parse.urlencode({'name': name, 'count': 5})
        try:
            req = Request(GEOCODING_URL + '?' + query, headers={'User-Agent': self.user_agent})
            with urlopen(req, timeout=GEOCODING_TIMEOUT_S) as response:
                results = json.load(response).get('results', [])
        except (OSError, ValueError, http.client.HTTPException) as e:
            print("Error: Failed to look up location ({})".format(e))
            print("You can enter coordinates instead")
            return None
        if not results:
            print('Location not found: "{}" (try a city name, or enter coordinates)'.format(name))
            return None

        def full_name(result):
            parts = [result.get(field) for field in ('name', 'admin1', 'country')]
            return ', '.join(part for part in parts if part)

        best = results[0]
        place = {
            'name': full_name(best),
            'latitude': best['latitude'],
            'longitude': best['longitude'],
            'elevation': best.get('elevation') or 0.0,
        }
        others = [other for other in dict.fromkeys(map(full_name, results)) if other != place['name']]
        if others:
            print('Using "{}". Other matches: {}'.format(place['name'], '; '.join(others)))
        places[key] = place
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(places, f, indent=2)
        return place

    def get_location(self, given_location=None):
        ''' Get user location based on input '''
        print('Location input examples:')
        print('    "San Francisco, CA, USA"')
        print('    "37.7749295,  -122.4194155,  15.60"')
        print('    "37:46:29.7N, -122:25:09.9E, 15.60"')
        print('')
        input_function = input
        self.home = ephem.Observer()
        coords = None
        while True:
            if given_location:
                print('Given location: "{}"'.format(given_location))
                location_keyword = given_location
                given_location = None
            else:
                location_keyword = input_function(
                    'Enter location ["{}"]: '.format(self.default_location))
            if not location_keyword or location_keyword.isspace():
                location_keyword = self.default_location
            coords = self._parse_coords(location_keyword)
            if coords:
                self.location = location_keyword
                (self.latitude, self.longitude, self.elevation) = coords
                self.elevation = float(self.elevation)
                self.friendly_location = "coordinates"
                break
            else:
                place = self.find_place(location_keyword)
                if place:
                    self.location = location_keyword
                    self.latitude = place['latitude']
                    self.longitude = place['longitude']
                    self.elevation = place['elevation']
                    self.friendly_location = place['name']
                    break
        self.config['main']['default_location'] = self.location
        self.home.elevation = self.elevation  # meters
        self.home.lat = str(self.latitude)  # +N
        self.home.lon = str(self.longitude)  # +E
        print("Found: {}N, {}E, {:0.2f}m".format(
            self.home.lat, self.home.lon, self.home.elevation))
        self.friendly_location = "{} ({:4.7f}N, {:4.7f}E) {:0.2f}m".format(
            self.friendly_location,
            self.home.lat / ephem.degree,
            self.home.lon / ephem.degree,
            self.home.elevation)
        print("Location: {}".format(self.friendly_location))
        print()

    def show_sources(self, source_nums):
        ''' Hide satellites that aren't in any of the given sources '''
        for sat in self.savedsats:
            visible = [listing for num, listing in sat['listings'].items() if num in source_nums]
            sat['hidden'] = not visible
            sat.update((visible or list(sat['listings'].values()))[-1])

    def find_sats(self, text):
        ''' Find satellites by exact name, number or designator, else by partial name '''
        text = text.strip().casefold()
        if not text:
            return []
        number = format_catalog_number(text)
        exact = [s for s in self.savedsats
                 if text in (s['name'].casefold(), s['designator'].casefold())
                 or number == s['number']]
        return exact or [s for s in self.savedsats if text in s['name'].casefold()]

    def suggest_sats(self, text):
        ''' Get the best few matches for partially typed text '''
        text = text.strip().casefold()
        if not text:
            return []
        ranked = []
        for idx, sat in enumerate(self.savedsats):
            name = sat['name'].casefold()
            if name.startswith(text):
                rank = 0
            elif sat['number'].lstrip('0').startswith(text) or sat['designator'].casefold().startswith(text):
                rank = 1
            elif text in name:
                rank = 2
            else:
                continue
            ranked.append((rank, name, idx))
        return [self.savedsats[idx] for _, _, idx in heapq.nsmallest(MAX_SUGGESTIONS, ranked)]

    def plot_sats(self):
        warnings.filterwarnings(
            "ignore",
            ".*Using default event loop until function specific to this GUI is implemented")
        print('-' * 79)
        print()
        self.plt.rcParams['toolbar'] = 'None'
        fig = self.plt.figure(1)
        DPI = fig.get_dpi()
        fig.set_size_inches(
            int(self.window_size[0]) / float(DPI),
            int(self.window_size[1]) / float(DPI))
        # mng = self.plt.get_current_fig_manager()
        # mng.resize(1600,900)
        if fig.canvas.manager:
            fig.canvas.manager.set_window_title(self.win_label)
        self.curr_time = time.time()
        self.curr_date = datetime.now(timezone.utc)
        errored_sats = set()
        picked_sats = []
        plotted_sats = []
        last_picked = [None]  # Keep data mutable
        update_lock = threading.Lock()
        close_event = threading.Event()
        ax = None

        def handle_close(event):
            print()
            print("Event received ({:s})".format(event.name))
            close_event.set()
        fig.canvas.mpl_connect('close_event', handle_close)

        def onpick(event):
            ''' These *only* happen with data points get clicked by any button '''
            # print("Picked  in", time.time(), event.mouseevent)
            last_picked[0] = event.mouseevent
            if time.time() - self.curr_time < self.click_wait_s:  # Rate limiting
                return
            self.curr_time = time.time()
            update_lock.acquire(True)
            # Several markers can be under the cursor, so use the nearest one
            points = event.artist.get_offset_transform().transform(event.artist.get_offsets()[event.ind])
            distances = np.hypot(points[:, 0] - event.mouseevent.x, points[:, 1] - event.mouseevent.y)
            satdata = plotted_sats[event.ind[np.argmin(distances)]]
            if satdata['picked']:
                satdata['picked'] = False
                if satdata in picked_sats:
                    picked_sats.remove(satdata)
            else:
                satdata['picked'] = True
                picked_sats.append(satdata)
            update_lock.release()
            # print("Picked  out", time.time(), event.mouseevent)
        fig.canvas.mpl_connect('pick_event', onpick)

        def onclick(event):
            ''' These follow onpick() events as well '''
            # print("Clicked at", time.time(), event)
            if time.time() - self.curr_time < self.click_wait_s:  # Rate limiting
                return
            self.curr_time = time.time()
            update_lock.acquire(True)
            if last_picked[0] == event:
                pass  # print("Part of last pick")
            else:
                if event.button == 3:
                    for satdata in picked_sats[:]:
                        satdata['picked'] = False
                    del picked_sats[:]
            update_lock.release()
        fig.canvas.mpl_connect('button_press_event', onclick)
        fig.canvas.mpl_connect('button_press_event', self.open_clicked_sat)

        def track_sats(sats):
            with update_lock:
                added = [s for s in sats if not s['picked']]
                for satdata in added:
                    satdata['picked'] = True
                    picked_sats.append(satdata)
            return len(added)
        # Keep a reference, since matplotlib only holds weak ones to the handlers
        self.search_box = SatSearchBox(fig, self.find_sats, self.suggest_sats, track_sats)

        labels_ax = fig.add_axes((0.595, 0.03, 0.12, 0.035), frameon=False)
        labels_check = CheckButtons(labels_ax, ['Show labels'], [True])

        sources_height = 0.021 * len(self.sources)
        sources_ax = fig.add_axes((0.6, 0.075, 0.18, sources_height), frameon=False)
        sources_ax.set_title('Data sources:', loc='left', fontsize='medium')
        sources_check = CheckButtons(
            sources_ax,
            ['{name} ({count})'.format(**source) for source in self.sources],
            [source['show'] for source in self.sources],
            frame_props={'s': 90, 'facecolor': [source['color'] for source in self.sources], 'edgecolor': 'black'},
            check_props={'s': 45, 'facecolor': [contrasting_color(source['color']) for source in self.sources]})

        def onsources(_=None):
            shown = zip(self.sources, sources_check.get_status())
            self.show_sources({source['num'] for source, checked in shown if checked})
        sources_check.on_clicked(onsources)
        onsources()  # Some sources can start out hidden

        sites_ax = fig.add_axes((0.8, 0.02, 0.12, 0.09), frameon=False)
        sites_ax.set_title('Open satellites in:', loc='left', fontsize='medium')
        self.site_buttons = RadioButtons(sites_ax, list(SATELLITE_SITES))

        while True:
            if close_event.is_set():
                self.plt.close(fig)
                self.plt.close()
                break
            update_lock.acquire(True)
            if self.secs_per_step:
                self.curr_date += timedelta(seconds=self.secs_per_step)
            else:
                self.curr_date = datetime.now(timezone.utc)
            self.home.date = self.curr_date
            theta_plot = []
            radius_plot = []
            colors = []
            plot_idx = 0
            noted_sats = []
            plotted_sats = []
            for satdata in self.savedsats:  # for each satellite in the savedsats list
                satdata['plot_idx'] = None
                satdata['has_position'] = False
                if satdata['hidden'] and not satdata['picked']:
                    continue
                try:
                    satdata['body'].compute(self.home)
                    alt = satdata['body'].alt
                except ValueError:
                    # print("Date out of range")
                    pass
                except RuntimeError:
                    if satdata['number'] not in errored_sats:
                        errored_sats.add(satdata['number'])
                        print("Cannot compute position for {} {} {} - has it deorbited?".format(
                            satdata['name'], satdata['number'], satdata['designator']))
                else:
                    satdata['has_position'] = True
                    if math.degrees(alt) > 0.0:
                        satdata['plot_idx'] = plot_idx
                        radius_plot.append(math.cos(satdata['body'].alt))
                        theta_plot.append(satdata['body'].az)
                        colors.append(satdata['color'])
                        if satdata['picked']:
                            noted_sats.append(satdata)  # Finalized data here
                        plotted_sats.append(satdata)
                        plot_idx += 1
            # plot initialization and display
            if not ax:
                ax = self.plt.subplot(111, polar=True)
                self.plt.subplots_adjust(left=0.05, right=0.6)
            ax.cla()  # a bit less heavy than self.plt.cla()?

            marker = MarkerStyle(marker='o', fillstyle='full')
            # Note: you can't currently pass multiple marker styles in an array
            ax.scatter(theta_plot, radius_plot, marker=marker,
                       picker=1,  # This sets the tolerance for clicking on a point
                       c=colors, edgecolors=self.color_outline, alpha=self.color_alpha,
                       clip_on=False,  # Don't cut off markers at the horizon
                       )
            self.mark_tracked_sats(
                ax=ax, tracked_sats=noted_sats, show_labels=labels_check.get_status()[0])
            title_locn = self.friendly_location
            title_date = "{}.{:02d} UTC".format(
                self.curr_date.strftime('%Y-%m-%d %H:%M:%S'),
                int(round(self.curr_date.microsecond / 10000.0)))
            title_stat = "Satellites overhead: {}".format(len(plotted_sats))
            ax.set_title('\n'.join([title_locn, title_date, title_stat]), va='bottom')
            ax.set_facecolor('ivory')
            ax.set_theta_offset(np.pi / 2.0)  # Top = 0 deg = North
            ax.set_theta_direction(-1)  # clockwise
            ax.set_rmax(1.0)
            ax.grid(True)
            ax.set_xticks(np.arange(8) * np.pi / 4.0)
            ax.xaxis.set_ticklabels(['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'])
            ax.yaxis.set_ticklabels([])  # hide radial tick labels
            self.notate_sat_data(ax=ax, noted_sats=picked_sats)
            update_lock.release()
            try:
                self.plt.pause(self.update_pause_ms / 1000.0)
                # pause() would otherwise bring the window to the front on every frame
                self.plt.rcParams['figure.raise_window'] = False
            except Exception as e:  # pylint: disable=broad-except
                # Ignore this specific tkinter error on close (intrinsic to pyplot)
                is_close_error = (
                    repr(e).startswith("TclError")
                    and str(e).startswith("can't invoke \"update\" command:"))
                if not is_close_error:
                    raise e
                break

    def mark_tracked_sats(self, ax, tracked_sats, show_labels=True):
        ''' Draw stars over the tracked satellites that are overhead '''
        if not tracked_sats:
            return
        thetas = [float(s['body'].az) for s in tracked_sats]
        radii = [math.cos(s['body'].alt) for s in tracked_sats]
        # No picker here: clicks go to the regular markers underneath
        ax.scatter(thetas, radii, marker='*', s=300, zorder=3,
                   c=self.color_tracked, edgecolors='black', clip_on=False)
        if not show_labels:
            return
        for satdata, theta, radius in zip(tracked_sats, thetas, radii):
            in_east = theta < math.pi  # Keep labels inside the plot
            ax.annotate(
                satdata['name'],
                xy=(theta, radius),
                xytext=(-12 if in_east else 12, 0),
                textcoords='offset points',
                horizontalalignment='right' if in_east else 'left',
                verticalalignment='center',
                fontweight='bold',
                bbox={'boxstyle': 'round,pad=0.2', 'facecolor': 'white', 'alpha': 0.8, 'edgecolor': 'none'},
                zorder=4,
            )

    def open_clicked_sat(self, event):
        ''' Open a web page about the satellite clicked in the tracking list '''
        # The plot and search box are axes, but the list is outside of them
        if event.button != 1 or event.inaxes or not self.list_text or not self.list_sats:
            return
        bbox = self.list_text.get_window_extent()
        if not bbox.contains(event.x, event.y):
            return
        lines = self.list_text.get_text().count('\n') + 1
        line = int((bbox.y1 - event.y) / bbox.height * lines)
        row = line - (lines - len(self.list_sats))  # Skip the headings
        if 0 <= row < len(self.list_sats):
            sat = self.list_sats[row]
            if is_placeholder_number(sat['number']):
                self.search_box.status.set_text(
                    'No web page: {} is a placeholder number'.format(sat['number']))
            else:
                url = SATELLITE_SITES[self.site_buttons.value_selected]
                webbrowser.open(url.format(int(sat['number'])))

    def notate_sat_data(self, ax, noted_sats):
        row = '{:<3.3} {:<25.25} {:<10} {:<9.9} {:<11.11} {:>6} {:>6} {:>6} {:>6} {:>5}'
        notes = ['Tracking list:', '']
        if noted_sats:
            notes[0] = 'Tracking list (click a row to open it in {}):'.format(self.site_buttons.value_selected)
            notes.append(row.format('Src', 'Name', 'Look', 'Number', 'Designator', 'Alt', 'Az', 'RA', 'Dec', 'Age'))
        else:
            notes.append('(none)')
        for satdata in noted_sats:
            # PyEphem can leave bogus values behind when it can't compute a position
            if satdata['has_position']:
                body = satdata['body']
                angles = [math.degrees(angle) for angle in (body.alt, body.az, body.ra, body.dec)]
                look = friendly_position(*angles[:2])
                position = ['{:.2f}'.format(angle) for angle in angles]
            else:
                look = 'n/a'
                position = ['n/a'] * 4
            notes.append(row.format(
                satdata['source_num'], satdata['name'], look,
                satdata['number'], satdata['designator'], *position,
                friendly_age(self.home.date - satdata['body']._epoch)))
        self.list_sats = list(noted_sats)
        self.list_text = ax.text(
            0.585, 0.87, '\n'.join(notes),
            transform=ax.figure.transFigure,
            horizontalalignment='left',
            verticalalignment='top',
            family='monospace',
            fontsize=8,
        )


if __name__ == "__main__":
    print()
    print('-' * 79)

    location_arg = None
    if len(sys.argv) > 1:
        location_arg = sys.argv[1]

    sdv = SatDataViz()
    sdv.get_location(given_location=location_arg)
    sdv.process_sources()
    sdv.save_config()
    sdv.plot_sats()

    print()
    print("Exiting...")
