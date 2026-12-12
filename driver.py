#!/usr/bin/env python3
"""Native BlueZ -> com.victronenergy.evcharger service, no pip dependencies."""
import collections
import json
import logging
import math
import os
import re
from pathlib import Path
import signal
import sys
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

sys.path.insert(0, '/opt/victronenergy/dbus-systemcalc-py/ext/velib_python')
from vedbus import VeDbusService
from protocol import Frames, Energy, RX, TX, SERVICE, telemetry, victron_status, current_raw
from solar import target_current

VERSION = '0.2.0'
BASE = Path(__file__).resolve().parent
PROPS = 'org.freedesktop.DBus.Properties'
DEVICE = 'org.bluez.Device1'
CHAR = 'org.bluez.GattCharacteristic1'
ADAPTER = 'org.bluez.Adapter1'
LOG = logging.getLogger('easywallbox')


def save_json(path, data, mode=0o600):
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w') as stream:
        json.dump(data, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.chmod(mode)
    temporary.replace(path)


class Agent(dbus.service.Object):
    def __init__(self, bus, driver):
        self.path = '/com/easywallbox/agent'
        super().__init__(bus, self.path)
        self.driver = driver

    def check(self, device):
        if str(device) != self.driver.device_path:
            raise dbus.exceptions.DBusException('Unexpected device', name='org.bluez.Error.Rejected')

    @dbus.service.method('org.bluez.Agent1', in_signature='', out_signature='')
    def Release(self):
        pass

    @dbus.service.method('org.bluez.Agent1', in_signature='o', out_signature='s')
    def RequestPinCode(self, device):
        self.check(device)
        LOG.info('BlueZ requested pairing PIN')
        return self.driver.config['pairing_pin']

    @dbus.service.method('org.bluez.Agent1', in_signature='o', out_signature='u')
    def RequestPasskey(self, device):
        self.check(device)
        LOG.info('BlueZ requested pairing passkey')
        return dbus.UInt32(int(self.driver.config['pairing_pin']))

    @dbus.service.method('org.bluez.Agent1', in_signature='ou', out_signature='')
    def RequestConfirmation(self, device, passkey):
        self.check(device)
        if int(passkey) != int(self.driver.config['pairing_pin']):
            raise dbus.exceptions.DBusException('Unexpected passkey', name='org.bluez.Error.Rejected')

    @dbus.service.method('org.bluez.Agent1', in_signature='o', out_signature='')
    def RequestAuthorization(self, device):
        self.check(device)

    @dbus.service.method('org.bluez.Agent1', in_signature='os', out_signature='')
    def AuthorizeService(self, device, uuid):
        self.check(device)

    @dbus.service.method('org.bluez.Agent1', in_signature='', out_signature='')
    def Cancel(self):
        LOG.info('Pairing cancelled')


class Driver:
    def __init__(self):
        self.config_path = BASE / 'config.json'
        self.config = json.loads(self.config_path.read_text())
        if not re.fullmatch(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', self.config.get('address', '')):
            raise ValueError('Set a valid charger address in config.json')
        if not re.fullmatch(r'\d{1,6}', self.config.get('pairing_pin', '')) or not re.fullmatch(r'\d{4}', self.config.get('auth_pin', '')):
            raise ValueError('Set QR P: and A: codes as strings in config.json')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', self.config.get('service_suffix', 'ble')):
            raise ValueError('Invalid service_suffix')
        if self.config.get('phase', 3) not in (1, 2, 3):
            raise ValueError('phase must be 1, 2 or 3')
        self.state_path = BASE / 'energy.json'
        try:
            saved = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            saved = {}
        self.energy = Energy(saved)
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(self.bus.get_object('org.bluez', '/'), 'org.freedesktop.DBus.ObjectManager')
        self.agent = Agent(self.bus, self)
        self.agent_manager = dbus.Interface(self.bus.get_object('org.bluez', '/org/bluez'), 'org.bluez.AgentManager1')
        self.agent_manager.RegisterAgent(self.agent.path, 'KeyboardOnly')
        self.bus.add_signal_receiver(self.changed, dbus_interface=PROPS, signal_name='PropertiesChanged', bus_name='org.bluez', path_keyword='object_path')
        self.device_path = None
        self.adapter_path = None
        self.rx = None
        self.tx_path = None
        self.phase = 'waiting'
        self.deadline = 0
        self.next_connect = 0
        self.next_poll = 0
        self.last_good = 0
        self.last_save = time.monotonic()
        self.scanning = False
        self.frames = Frames()
        self.queue = collections.deque()
        self.pending = None
        self.sample = None
        self.safe_limit = 0
        self.user_limit = None
        self.control_busy = False
        self.control_completion = None
        self.auto_armed = False
        self.auto_blocked = False
        self.auto_next_action = 0
        self.grid_next_read = 0
        self.grid_index = None
        self.grid_owner = None
        self.grid_changed = 0
        self.grid_seen_update = False
        self.grid_power = None
        self.grid_voltage = 230.0
        self.grid_valid = False
        self.generation = 0
        self.service = self.make_service()
        self.timer = GLib.timeout_add(250, self.tick)
        LOG.info('easyWallbox driver %s started; device %s', VERSION, self.config['address'])

    def make_service(self):
        name = 'com.victronenergy.evcharger.easywallbox_' + self.config.get('service_suffix', 'ble')
        service = VeDbusService(name, bus=self.bus, register=False)
        values = {
            '/Mgmt/ProcessName': str(BASE / 'driver.py'), '/Mgmt/ProcessVersion': VERSION,
            '/Mgmt/Connection': 'Bluetooth LE ' + self.config['address'],
            '/DeviceInstance': int(self.config['device_instance']), '/ProductId': 0xFFFF,
            '/ProductName': 'easyWallbox BLE', '/CustomName': self.config['custom_name'],
            '/FirmwareVersion': None, '/HardwareVersion': None,
            '/Serial': self.config['serial'], '/Connected': 0, '/DeviceType': 0,
            '/Model': self.config.get('model', 'easyWallbox'), '/Role': 'evcharger', '/NrOfPhases': 1,
            '/Position': int(self.config['position']), '/Mode': 0,
            '/MinCurrent': 6, '/MaxCurrent': min(32, float(self.config['maximum_current'])),
            '/SetCurrent': None, '/StartStop': None, '/Status': None,
            '/Current': None, '/Ac/Power': None,
            '/Ac/Energy/Forward': self.energy.total, '/Session/Energy': self.energy.session,
            '/Session/Time': int(self.energy.seconds), '/ErrorCode': 0,
            '/Diagnostics/Connection': 'Starting', '/Diagnostics/CommandState': 'Idle',
            '/Diagnostics/LastError': '', '/Diagnostics/LastReply': '',
            '/Diagnostics/TelemetryAge': None, '/Diagnostics/RawState': None,
            '/Diagnostics/ControlPilot': None, '/Diagnostics/DpmEnabled': None,
            '/Diagnostics/SafeCurrent': None, '/Diagnostics/DpmLimit': None,
            '/Diagnostics/RequestedCurrent': None, '/Diagnostics/RequestedStartStop': None,
            '/Diagnostics/EnergySource': 'Integrated fresh BLE power; totals since driver installation',
            '/Diagnostics/SupportedModes': 'Manual; Auto L3 surplus with 1.8 kW minimum. Scheduled unsupported.',
            '/Diagnostics/SupplyPhase': int(self.config.get('phase', 3)),
            '/Diagnostics/Solar/Phase': 3,
            '/Diagnostics/Solar/GridService': self.config.get('solar_grid_service', ''),
            '/Diagnostics/Solar/GridPower': None, '/Diagnostics/Solar/Voltage': None,
            '/Diagnostics/Solar/GridAge': None, '/Diagnostics/Solar/GridFresh': 0,
            '/Diagnostics/Solar/AvailablePower': None, '/Diagnostics/Solar/TargetCurrent': None,
            '/Diagnostics/Solar/TargetPower': None, '/Diagnostics/Solar/GridSupplement': None,
            '/Diagnostics/Solar/MinimumPower': self.config.get('solar_minimum_power', 1800),
            '/Diagnostics/Solar/State': 'Manual', '/Diagnostics/Solar/Armed': 0,
        }
        for phase in (1, 2, 3):
            active = phase == int(self.config.get('phase', 3))
            values[f'/Ac/L{phase}/Power'] = None if active else 0
            values[f'/Ac/L{phase}/Current'] = None if active else 0
            values[f'/Ac/L{phase}/Voltage'] = None
        writable = {'/CustomName', '/Position', '/Mode', '/MaxCurrent', '/SetCurrent', '/StartStop'}
        amp_paths = {'/Current', '/SetCurrent', '/MaxCurrent', '/MinCurrent', '/Ac/L1/Current'}
        for path, value in values.items():
            unit = ' A' if path in amp_paths else ' W' if path.endswith('/Power') else ' kWh' if path.endswith('/Energy') or path == '/Ac/Energy/Forward' else ''
            def format_value(path, value, unit=unit):
                if value is None:
                    return '---'
                return (f'{value:.2f}' if isinstance(value, float) else str(value)) + unit
            service.add_path(path, value, writeable=path in writable,
                             onchangecallback=self.write if path in writable else None,
                             gettextcallback=format_value)
        service.register()
        return service

    def put(self, path, value):
        if self.service[path] != value:
            self.service[path] = value

    def diagnostic(self, text, error=False):
        self.put('/Diagnostics/Connection', text)
        (LOG.warning if error else LOG.info)(text)
        if error:
            self.put('/Diagnostics/LastError', text)

    def objects(self):
        return self.manager.GetManagedObjects(timeout=5)

    def interface(self, path, name):
        return dbus.Interface(self.bus.get_object('org.bluez', path), name)

    def stop_scan(self):
        if self.scanning and self.adapter_path:
            self.interface(self.adapter_path, ADAPTER).StopDiscovery(reply_handler=lambda: None, error_handler=lambda err: None)
        self.scanning = False

    def attempt(self):
        self.phase = 'discovering'
        try:
            objects = self.objects()
            adapters = [(str(path), props[ADAPTER]) for path, props in objects.items() if ADAPTER in props and props[ADAPTER].get('Powered')]
            if not adapters:
                self.diagnostic('No powered Bluetooth adapter', True)
                self.phase = 'waiting'
                self.next_connect = time.monotonic() + 15
                return
            self.adapter_path = adapters[0][0]
            matches = [(str(path), props[DEVICE]) for path, props in objects.items() if DEVICE in props and str(props[DEVICE].get('Address', '')).upper() == self.config['address'].upper()]
            if not matches:
                self.phase = 'scanning'
                self.deadline = time.monotonic() + 20
                self.interface(self.adapter_path, ADAPTER).SetDiscoveryFilter(dbus.Dictionary({'Transport': dbus.String('le')}, signature='sv'))
                self.interface(self.adapter_path, ADAPTER).StartDiscovery(reply_handler=lambda: None, error_handler=self.fail)
                self.scanning = True
                self.diagnostic('Scanning for easyWallbox')
                return
            self.device_path, properties = matches[0]
            self.stop_scan()
            self.phase = 'pairing'
            self.deadline = time.monotonic() + 45
            if properties.get('Paired'):
                self.connect_device()
            else:
                self.diagnostic('Pairing with easyWallbox')
                self.interface(self.device_path, DEVICE).Pair(reply_handler=self.connect_device, error_handler=self.fail, timeout=40)
        except dbus.DBusException as exc:
            self.fail(exc)

    def connect_device(self):
        self.phase = 'connecting'
        self.deadline = time.monotonic() + 40
        self.diagnostic('Connecting and resolving GATT')
        def connected():
            self.phase = 'resolving'
        def failed(exc):
            if 'AlreadyConnected' in str(exc):
                connected()
            else:
                self.fail(exc)
        self.interface(self.device_path, DEVICE).Connect(reply_handler=connected, error_handler=failed, timeout=30)

    def resolve(self):
        try:
            objects = self.objects()
            props = objects.get(self.device_path, {}).get(DEVICE, {})
            if not props.get('ServicesResolved'):
                return
            chars = {str(p[CHAR]['UUID']).lower(): str(path) for path, p in objects.items() if CHAR in p and str(path).startswith(self.device_path + '/')}
            if RX not in chars or TX not in chars:
                return
            self.rx = self.interface(chars[RX], CHAR)
            self.tx_path = chars[TX]
            self.phase = 'notifying'
            self.frames = Frames()
            self.interface(self.tx_path, CHAR).StartNotify(reply_handler=self.authenticate, error_handler=self.fail)
        except dbus.DBusException as exc:
            self.fail(exc)

    def authenticate(self):
        self.phase = 'handshake'
        self.diagnostic('Authenticating BLE')
        self.enqueue('$BLE,AUTH,' + self.config['auth_pin'], '$BLE,AUTH,', self.authenticated, self.fail)

    def authenticated(self, line):
        if line != '$BLE,AUTH,OK':
            self.fail('BLE authentication rejected')
            return
        for command in ('$EEP,READ,IDX,174', '$EEP,READ,IDX,156', '$EEP,READ,IDX,158', '$EEP,READ,IDX,178', '$DATA,READ,HS'):
            self.enqueue(command, command + ',', None, self.fail)
        self.enqueue('$DATA,READ,AD', '$DATA,READ,AD,', self.online, self.fail)

    def online(self, line):
        if not self.sample or time.monotonic() - self.last_good > 2:
            self.fail('No valid initial telemetry')
            return
        self.phase = 'online'
        self.put('/Connected', 1)
        self.put('/Diagnostics/LastError', '')
        self.diagnostic('Online')
        self.next_poll = time.monotonic() + self.config['poll_seconds']

    def enqueue(self, text, prefix, success=None, failure=None, write=False):
        self.queue.append({'text': text, 'prefix': prefix, 'success': success, 'failure': failure, 'write': write})

    def send_next(self):
        if self.pending or not self.queue or not self.rx:
            return
        item = self.queue.popleft()
        item['deadline'] = time.monotonic() + 15
        self.pending = item
        visible = '$BLE,AUTH,****' if item['text'].startswith('$BLE,AUTH,') else item['text']
        LOG.info('TX %s', visible)
        def failed(exc):
            if self.pending is item:
                self.pending = None
                if item['failure']:
                    item['failure'](str(exc))
        self.rx.WriteValue(dbus.Array((dbus.Byte(x) for x in (item['text'] + '\n').encode('ascii')), signature='y'),
                           dbus.Dictionary({'type': dbus.String('request')}, signature='sv'),
                           reply_handler=lambda: None, error_handler=failed, timeout=12)

    def changed(self, interface, changed, invalidated, object_path=None):
        if interface == DEVICE and str(object_path) == self.device_path and 'Connected' in changed and not changed['Connected'] and self.phase not in ('pairing', 'connecting', 'waiting'):
            self.fail('Bluetooth disconnected')
        if interface != CHAR or str(object_path) != self.tx_path or 'Value' not in changed:
            return
        try:
            for line in self.frames.feed(bytes(changed['Value'])):
                self.line(line)
        except (ValueError, UnicodeError) as exc:
            LOG.warning('Invalid BLE frame: %s', exc)

    def line(self, line):
        LOG.info('RX %s', line)
        self.put('/Diagnostics/LastReply', line)
        valid = True
        try:
            if line.startswith('$DATA,READ,AD,'):
                self.publish(telemetry(line))
            elif line.startswith('$EEP,READ,IDX,'):
                parts = line.split(',')
                idx, raw = int(parts[3]), int(parts[4])
                if idx == 174:
                    self.user_limit = raw / 10
                    self.put('/SetCurrent', self.user_limit)
                elif idx == 156:
                    self.safe_limit = raw / 10
                    self.put('/Diagnostics/SafeCurrent', self.safe_limit)
                    self.put('/MaxCurrent', min(32, self.safe_limit, self.config['maximum_current']))
                elif idx == 158:
                    self.put('/Diagnostics/DpmLimit', raw / 10)
                elif idx == 178:
                    self.put('/Diagnostics/DpmEnabled', int(bool(raw)))
            elif line.startswith('$DATA,READ,HS,'):
                parts = line.split(',')[3:]
                if len(parts) == 6:
                    self.put('/HardwareVersion', '.'.join(parts[:3]))
                    self.put('/FirmwareVersion', '.'.join(parts[3:]))
        except (ValueError, IndexError) as exc:
            valid = False
            LOG.warning('Rejected response: %s', exc)
        item = self.pending
        if item and (line.startswith(item['prefix']) or line.startswith('$ERR,')):
            self.pending = None
            if line.startswith('$ERR,') or ',FAIL' in line or not valid:
                if item['failure']:
                    item['failure']('Rejected or invalid response: ' + line)
            elif item['success']:
                item['success'](line)

    def publish(self, sample):
        now = time.monotonic()
        self.energy.update(sample, now, self.config['stale_seconds'])
        self.sample = sample
        self.last_good = now
        self.safe_limit = sample['safe']
        self.user_limit = sample['user']
        values = {
            '/Status': victron_status(sample['state']), '/Current': sample['current'],
            '/Ac/Power': sample['power'], '/SetCurrent': sample['user'],
            '/MaxCurrent': min(32, sample['safe'], self.config['maximum_current']),
            '/Diagnostics/ControlPilot': sample['cp'], '/Diagnostics/RawState': sample['state'],
            '/Diagnostics/DpmEnabled': int(sample['dpm']), '/Diagnostics/SafeCurrent': sample['safe'],
            '/Diagnostics/TelemetryAge': 0, '/Ac/Energy/Forward': round(self.energy.total, 6),
            '/Session/Energy': round(self.energy.session, 6), '/Session/Time': int(self.energy.seconds),
            '/ErrorCode': 1 if sample['state'] == 12 else 0,
        }
        supply_phase = int(self.config.get('phase', 3))
        values[f'/Ac/L{supply_phase}/Power'] = sample['power']
        values[f'/Ac/L{supply_phase}/Current'] = sample['current']
        if not self.control_busy:
            values['/StartStop'] = int(self.auto_armed) if self.service['/Mode'] == 1 else int(sample['state'] in (6, 8))
        with self.service as group:
            for path, value in values.items():
                group[path] = value
        if sample['state'] == 12:
            self.put('/Diagnostics/LastError', 'easyWallbox reports error state 12; inspect charger app')
        if self.phase == 'online':
            self.put('/Connected', 1)

    def fresh(self):
        return self.phase == 'online' and time.monotonic() - self.last_good < self.config['stale_seconds']

    def write(self, path, value, internal=False, completion=None):
        try:
            if path == '/Mode':
                mode = int(value)
                if mode not in (0, 1):
                    raise ValueError('Scheduled mode is not implemented')
                if self.control_busy:
                    raise ValueError('Wait for the current command to finish before changing mode')
                if mode == 1:
                    if self.config.get('phase', 3) != 3 or self.config['position'] != 1:
                        raise ValueError('Auto is configured only for L3 / AC-in')
                    target_current(None, 0, self.grid_voltage, min(self.safe_limit or 32, self.config['maximum_current']), self.config.get('solar_minimum_power', 1800))
                self.auto_armed = mode == 1
                self.auto_blocked = False
                self.auto_next_action = 0
                self.put('/Diagnostics/Solar/Armed', int(self.auto_armed))
                self.put('/Diagnostics/LastError', '')
                if mode == 0 and self.sample and self.fresh():
                    self.put('/StartStop', int(self.sample['state'] in (6, 8)))
                return True
            if path == '/CustomName':
                name = str(value).strip()
                if not name or len(name) > 64:
                    return False
                self.config['custom_name'] = name
                save_json(self.config_path, self.config)
                return True
            if path == '/Position':
                if int(value) not in (0, 1):
                    return False
                if self.service['/Mode'] == 1:
                    raise ValueError('Switch to Manual before changing charger position')
                self.config['position'] = int(value)
                save_json(self.config_path, self.config)
                return True
            if path == '/MaxCurrent':
                maximum = float(value)
                if not math.isfinite(maximum) or not 6 <= maximum <= min(32, self.safe_limit):
                    raise ValueError('Maximum current exceeds charger safety limit')
                # A local software ceiling; never changes the hardware safety register.
                if self.user_limit is not None and maximum < self.user_limit:
                    raise ValueError('Reduce charging current first, then lower maximum')
                if self.service['/Mode'] == 1:
                    target_current(None, 0, self.grid_voltage, maximum, self.config.get('solar_minimum_power', 1800))
                self.config['maximum_current'] = maximum
                save_json(self.config_path, self.config)
                return True
            if not self.fresh():
                raise ValueError('No fresh BLE telemetry; command rejected')
            if self.control_busy:
                raise ValueError('A previous command is still being verified')
            if path == '/SetCurrent':
                if self.service['/Mode'] == 1 and not internal:
                    raise ValueError('Auto controls current; use MaxCurrent or switch to Manual')
                raw = current_raw(value, min(self.safe_limit, self.config['maximum_current']))
                self.control_busy = True
                self.control_completion = completion
                self.put('/Diagnostics/RequestedCurrent', raw / 10)
                self.put('/Diagnostics/CommandState', 'Pending current write')
                def verify(_):
                    self.enqueue('$EEP,READ,IDX,174', '$EEP,READ,IDX,174,', confirmed, self.control_error)
                def confirmed(line):
                    actual = int(line.split(',')[4])
                    if actual != raw:
                        self.control_error(f'Current readback mismatch: requested {raw / 10:g}, actual {actual / 10:g}')
                        return
                    self.put('/Diagnostics/CommandState', 'Current confirmed')
                    self.enqueue('$DATA,READ,AD', '$DATA,READ,AD,', None, self.poll_error)
                    self.finish_control(True)
                def uncertain(reason):
                    LOG.warning('Write outcome unknown (%s); readback only, no write retry', reason)
                    self.put('/Diagnostics/CommandState', 'Verifying uncertain current write')
                    verify(None)
                self.enqueue(f'$EEP,WRITE,IDX,174,{raw}', f'$EEP,WRITE,IDX,174,', verify, uncertain, write=True)
                return True
            if path == '/StartStop':
                if int(value) not in (0, 1):
                    return False
                requested = int(value)
                if self.service['/Mode'] == 1 and not internal:
                    self.auto_armed = bool(requested)
                    self.auto_blocked = False
                    self.auto_next_action = 0
                    self.put('/Diagnostics/Solar/Armed', requested)
                    if requested:
                        return True
                self.control_busy = True
                self.control_completion = completion
                self.put('/Diagnostics/RequestedStartStop', requested)
                self.put('/Diagnostics/CommandState', 'Pending START' if requested else 'Pending STOP')
                def refresh(_):
                    generation = self.generation
                    def guarded_check():
                        if self.generation == generation and self.phase == 'online':
                            return check()
                        return False
                    GLib.timeout_add_seconds(2, guarded_check)
                def check():
                    self.enqueue('$DATA,READ,AD', '$DATA,READ,AD,', confirm, self.control_error)
                    return False
                def confirm(line):
                    observed = self.sample['state']
                    enabled = observed in (6, 8)
                    self.put('/StartStop', int(self.auto_armed) if self.service['/Mode'] == 1 else int(enabled))
                    matched = (requested == 1 and enabled) or (requested == 0 and observed in (3, 5, 7))
                    self.put('/Diagnostics/CommandState', 'START/STOP state confirmed' if matched else 'START/STOP not confirmed; inspect status or reconnect car cable')
                    self.finish_control(matched)
                def uncertain(reason):
                    LOG.warning('START/STOP outcome unknown (%s); not repeated', reason)
                    refresh(None)
                action = 'START' if requested else 'STOP'
                self.enqueue(f'$CMD,CHARGE,{action},0', '$CMD,', refresh, uncertain, write=True)
                return True
        except (ValueError, TypeError, OSError) as exc:
            LOG.warning('D-Bus write rejected: %s', exc)
            self.put('/Diagnostics/LastError', str(exc))
        return False

    def control_error(self, reason):
        self.put('/Diagnostics/CommandState', 'Failed: ' + str(reason))
        self.put('/Diagnostics/LastError', str(reason))
        if self.user_limit is not None:
            self.put('/SetCurrent', self.user_limit)
        if self.sample:
            self.put('/StartStop', int(self.auto_armed) if self.service['/Mode'] == 1 else int(self.sample['state'] in (6, 8)))
        LOG.warning('Control failed: %s', reason)
        self.finish_control(False)

    def finish_control(self, success):
        self.control_busy = False
        callback, self.control_completion = self.control_completion, None
        if callback:
            def invoke():
                callback(success)
                return False
            GLib.idle_add(invoke)

    def read_grid(self, now):
        name = self.config.get('solar_grid_service', '')
        self.grid_valid = False
        try:
            owner = str(self.bus.get_name_owner(name))
            items = dbus.Interface(self.bus.get_object(name, '/'), 'com.victronenergy.BusItem').GetItems(timeout=3)
            def value(path):
                return items[path]['Value']
            if int(value('/Connected')) != 1:
                raise ValueError('Grid meter disconnected')
            index = int(value('/UpdateIndex'))
            if owner != self.grid_owner:
                self.grid_owner, self.grid_index = owner, index
                self.grid_changed = now
                self.grid_seen_update = False
            elif index != self.grid_index:
                self.grid_index = index
                self.grid_changed = now
                self.grid_seen_update = True
            watts = float(value('/Ac/L3/Power'))
            voltage = float(value('/Ac/L3/Voltage'))
            if not math.isfinite(watts) or not math.isfinite(voltage) or not 180 <= voltage <= 260:
                raise ValueError('Invalid L3 grid measurements')
            self.grid_power, self.grid_voltage = watts, voltage
            self.grid_valid = self.grid_seen_update and now - self.grid_changed < 20
        except (dbus.DBusException, KeyError, ValueError, TypeError) as exc:
            LOG.debug('Grid meter unavailable: %s', exc)
        self.put('/Diagnostics/Solar/GridPower', self.grid_power if self.grid_valid else None)
        self.put('/Diagnostics/Solar/Voltage', self.grid_voltage)
        self.put('/Diagnostics/Solar/GridAge', int(now - self.grid_changed) if self.grid_changed else None)
        self.put('/Diagnostics/Solar/GridFresh', int(self.grid_valid))

    def auto_result(self, success):
        self.auto_next_action = time.monotonic() + self.config.get('solar_interval_seconds', 15)
        if not success:
            self.auto_blocked = True
            self.put('/Diagnostics/Solar/State', 'Blocked: command not confirmed; switch Manual/Auto to rearm')

    def solar_tick(self, now):
        if now >= self.grid_next_read:
            self.grid_next_read = now + 5
            self.read_grid(now)
        if not self.fresh() or not self.sample:
            self.put('/Diagnostics/Solar/State', 'Waiting for BLE telemetry')
            return
        maximum = min(self.safe_limit, self.config['maximum_current'])
        try:
            target = target_current(self.grid_power if self.grid_valid else None,
                                    self.sample['power'], self.grid_voltage, maximum,
                                    self.config.get('solar_minimum_power', 1800),
                                    self.config.get('solar_reserve_power', 100))
        except ValueError as exc:
            self.put('/Diagnostics/Solar/State', str(exc))
            return
        self.put('/Diagnostics/Solar/AvailablePower', target['available'])
        self.put('/Diagnostics/Solar/TargetCurrent', target['amps'])
        self.put('/Diagnostics/Solar/TargetPower', target['power'])
        self.put('/Diagnostics/Solar/GridSupplement', target['grid_supplement'])
        if self.service['/Mode'] != 1:
            self.put('/Diagnostics/Solar/State', 'Manual; Auto target shown for information only')
            return
        if self.auto_blocked:
            return
        if not self.auto_armed:
            self.put('/Diagnostics/Solar/State', 'Paused by user')
            return
        if self.control_busy or self.pending or self.queue or now < self.auto_next_action:
            return
        state = self.sample['state']
        if state == 3:
            self.put('/Diagnostics/Solar/State', 'Waiting for car')
            return
        if state not in (5, 6, 7, 8):
            self.put('/Diagnostics/Solar/State', 'Charger fault or unsupported state; no Auto commands')
            return
        self.put('/Diagnostics/Solar/State', 'L3 surplus + 1.8 kW floor' if self.grid_valid else 'Meter unavailable: minimum power only')
        target_amps = target['amps']
        current = self.user_limit if self.user_limit is not None else 0
        # No STOP is sent for lack of PV. User STOP remains available.
        need_current = current < target['minimum_amps'] or abs(target_amps - current) >= 0.5
        generation = self.generation
        def after_limit(success):
            if not success:
                self.auto_result(False)
            elif self.service['/Mode'] == 1 and self.auto_armed and self.generation == generation and self.sample and self.sample['state'] in (5, 7):
                if not self.write('/StartStop', 1, internal=True, completion=self.auto_result):
                    self.auto_result(False)
            else:
                self.auto_result(True)
        if need_current or state in (5, 7):
            if not self.write('/SetCurrent', target_amps, internal=True, completion=after_limit):
                self.auto_result(False)
            else:
                self.auto_next_action = now + self.config.get('solar_interval_seconds', 15)

    def poll_error(self, reason):
        LOG.warning('Telemetry error: %s', reason)

    def invalidate(self):
        self.put('/Connected', 0)
        phase = int(self.config.get('phase', 3))
        for path in ('/Ac/Power', f'/Ac/L{phase}/Power', f'/Ac/L{phase}/Current', '/Current', '/Status', '/StartStop', '/SetCurrent', '/Diagnostics/ControlPilot'):
            self.put(path, None)
        self.energy.offline()

    def fail(self, reason):
        if self.phase == 'waiting':
            return
        self.diagnostic(str(reason), True)
        self.generation += 1
        self.stop_scan()
        self.phase = 'waiting'
        self.next_connect = time.monotonic() + 15
        self.queue.clear()
        self.pending = None
        self.rx = None
        self.tx_path = None
        if self.control_busy:
            self.control_error('BLE lost; last write outcome may be unknown. No write retry.')
        self.invalidate()
        if self.device_path:
            self.interface(self.device_path, DEVICE).Disconnect(reply_handler=lambda: None, error_handler=lambda exc: None)

    def tick(self):
        now = time.monotonic()
        try:
            if self.last_good:
                self.put('/Diagnostics/TelemetryAge', int(now - self.last_good))
            if self.phase == 'waiting' and now >= self.next_connect:
                self.attempt()
            elif self.phase == 'scanning':
                matches = [p for p, properties in self.objects().items() if DEVICE in properties and str(properties[DEVICE].get('Address', '')).upper() == self.config['address'].upper()]
                if matches:
                    self.attempt()
                elif now > self.deadline:
                    self.fail('Charger not found; close PC/phone BLE client')
            elif self.phase == 'resolving':
                self.resolve()
            if self.phase in ('pairing', 'connecting', 'resolving', 'notifying') and now > self.deadline:
                self.fail('Bluetooth connection timeout')
            if self.pending and now > self.pending['deadline']:
                item, self.pending = self.pending, None
                if item['failure']:
                    item['failure']('Response timeout')
            if self.phase == 'online':
                if now - self.last_good > self.config['stale_seconds']:
                    self.fail('BLE telemetry stale; controls disabled')
                elif now >= self.next_poll and not self.queue and not self.pending and not self.control_busy:
                    self.enqueue('$DATA,READ,AD', '$DATA,READ,AD,', None, self.poll_error)
                    self.next_poll = now + self.config['poll_seconds']
            self.solar_tick(now)
            self.send_next()
            if now - self.last_save > 60:
                save_json(self.state_path, self.energy.dump())
                self.last_save = now
        except Exception as exc:
            LOG.exception('Driver tick error')
            if self.phase == 'waiting':
                self.diagnostic(str(exc), True)
                self.next_connect = now + 15
            else:
                self.fail(str(exc))
        return True

    def shutdown(self):
        GLib.source_remove(self.timer)
        self.stop_scan()
        save_json(self.state_path, self.energy.dump())
        self.invalidate()
        if self.device_path:
            try:
                self.interface(self.device_path, DEVICE).Disconnect(timeout=3)
            except dbus.DBusException:
                pass
        try:
            self.agent_manager.UnregisterAgent(self.agent.path)
        except dbus.DBusException:
            pass


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', stream=sys.stdout)
    DBusGMainLoop(set_as_default=True)
    driver = Driver()
    loop = GLib.MainLoop()
    def stop(*args):
        loop.quit()
        return False
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, stop)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, stop)
    try:
        loop.run()
    finally:
        driver.shutdown()


if __name__ == '__main__':
    main()
