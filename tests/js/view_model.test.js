// Tests for the tab's view model; run with `node --test tests/js/*.test.js`.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const FILE = path.join(__dirname, "../../octoprint_pandabreath/static/js/pandabreath.js");

/** The few parts of Knockout the view model needs; computeds run on every read. */
const observable = (value) => {
    const subscribers = [];
    const access = (...args) => {
        if (!args.length) return value;
        const changed = value !== args[0];
        value = args[0];
        if (changed) subscribers.forEach((callback) => callback(value));
        return undefined;
    };
    access.subscribe = (callback) => subscribers.push(callback);
    return access;
};
const computed = (read) => {
    const access = () => read();
    access.subscribe = () => {};
    return access;
};
const ko = {
    observable,
    observableArray: (items) => observable(items || []),
    pureComputed: computed,
    unwrap: (value) => (typeof value === "function" ? value() : value)
};

const DEVICE = {
    connected: true,
    observe_only: false,
    locked: false,
    printer_state: 3,
    mode: "manual",
    heater_on: true,
    chamber_temp: 24,
    target_temp: 40,
    dry_target: 50,
    dry_timer_hours: 6,
    bed_temp_limit: 80,
    filter_threshold: 30
};

/**
 * Build the view model as OctoPrint does, showing `state`.
 *
 * `commands` collects what is sent, `answer` replies to it. `later(ms)` runs the
 * timers that are due by then, `notices` holds the toasts.
 */
const build = (state = {}, bed = undefined) => {
    const commands = [];
    const notices = [];
    const timers = [];
    const page = {commands, notices, fail: null, device: {...DEVICE, ...state}};
    const $ = (arg) => {
        if (typeof arg === "function") return arg();
        return {on() {}, modal() {}, length: 0};
    };
    $.extend = Object.assign;
    $.get = () => ({done: (callback) => callback(page.device)});
    const context = vm.createContext({
        $,
        ko,
        gettext: (text) => text,
        _: {sprintf: (text) => text},
        document: {getElementById: () => null},
        PNotify: function (options) {
            notices.push(options);
            this.remove = () => (options.removed = true);
        },
        OctoPrint: {
            getSimpleApiUrl: (plugin) => plugin,
            simpleApiCommand: (plugin, command, payload) => {
                commands.push([command, {...payload}]);
                const request = {
                    done: (callback) => {
                        if (!page.fail) callback({});
                        return request;
                    },
                    fail: (callback) => {
                        if (page.fail) callback({responseText: page.fail});
                        return request;
                    }
                };
                return request;
            }
        },
        setTimeout: (callback, ms) => timers.push({callback, ms}),
        setInterval() {},
        OCTOPRINT_VIEWMODELS: []
    });
    context.window = context;
    vm.runInContext(fs.readFileSync(FILE, "utf8"), context, {filename: FILE});
    const Model = context.OCTOPRINT_VIEWMODELS[0].construct;
    // As in OctoPrint's temperatureViewModel: `temperatures` is a plain object with the
    // samples of the graph, the current values are observables per heater.
    page.printer = {
        isOperational: observable(bed !== undefined),
        bedTemp: {actual: observable(bed || 0), target: observable(0)},
        tools: observable([{actual: observable(21), target: observable(0)}]),
        temperatures: {bed: {actual: [[0, bed || 0]], target: [[0, 0]]}}
    };
    page.model = new Model([{}, {settings: {}}, {}, page.printer]);
    page.model.applyState(page.device, {syncInputs: true});
    page.later = (ms) => {
        for (const timer of timers.filter((t) => t.ms <= ms)) {
            timers.splice(timers.indexOf(timer), 1);
            timer.callback();
        }
    };
    return page;
};

test("a value typed after a write survives the delayed reload", () => {
    const page = build();
    page.model.targetInput("42");
    page.model.applyTarget();
    page.device.target_temp = 42;

    page.model.targetInput("45"); // the buttons are free again, the reload is due
    page.later(8000);

    assert.equal(page.model.targetInput(), "45");
    page.model.applyTarget();
    assert.deepEqual(page.commands.at(-1), ["set_target", {value: 45}]);
});

test("the reload shows what the device made of a sent value", () => {
    const page = build();
    for (const [input, value, send, key, device] of [
        ["targetInput", "99", "applyTarget", "target_temp", 60],
        ["dryTargetInput", "99", "applyCustomDry", "dry_target", 60],
        ["dryTimerInput", "0", "applyCustomDry", "dry_timer_hours", 1],
        ["filterThresholdInput", "199", "applyFilterThreshold", "filter_threshold", 120],
        ["heaterThresholdInput", "10", "applyHeaterThreshold", "bed_temp_limit", 40]
    ]) {
        page.model[input](value);
        page.model[send]();
        page.device[key] = device;
        page.model.refresh();
        assert.equal(page.model[input](), device, input);
    }
});

test("a rejected value gives way to the last known one", () => {
    const page = build();
    page.fail = '{"error": "out of range"}';
    page.model.targetInput("500");
    page.model.applyTarget();

    assert.equal(page.model.targetInput(), 40);
    assert.equal(page.notices.at(-1).text, "out of range");
});

test("refreshing the settings drops unsent edits", () => {
    const page = build();
    page.model.targetInput("45");
    page.model.refreshSettings();
    page.later(8000);

    assert.equal(page.model.targetInput(), 40);
});

test("drying waits until the heaters of the printer are off and cold", () => {
    const {model, printer} = build({mode: "dry"}, 25);
    const tool = printer.tools()[0];
    const look = () => [
        model.prepareDryingBedOk(),
        model.prepareDryingToolsOk(),
        model.canPrepareDrying()
    ];
    assert.deepEqual(look(), [true, true, true]);

    printer.bedTemp.actual(60);
    assert.deepEqual(look(), [false, true, false]);
    printer.bedTemp.actual(25);
    printer.bedTemp.target(60);
    assert.deepEqual(look(), [false, true, false]);

    printer.bedTemp.target(0);
    tool.actual(180);
    assert.deepEqual(look(), [true, false, false]);

    // Without a connection OctoPrint keeps showing the last values.
    printer.isOperational(false);
    assert.deepEqual(look(), [true, true, true]);
});

test("a bed warmed by the dry cycle does not count as a hot printer", () => {
    const page = build({mode: "dry"}, 55);
    assert.equal(page.model.dryingBlockedByPrinter(), true);

    page.model.applyState({...page.device, is_running: true, drying_locked: true});
    assert.equal(page.model.dryingBlockedByPrinter(), false);
});

test("the power state tells heating from idle in every mode", () => {
    const state = (device, bed) => build(device, bed).model.heaterStateDetailed();

    assert.equal(state({heater_on: false}), "OFF");
    assert.equal(state({mode: "manual"}), "HEATING");
    assert.equal(state({mode: "manual", chamber_temp: 40}), "ON (idle)");
    assert.equal(state({mode: "manual", chamber_temp: null}), "ON (idle)");
    // Auto waits for the bed of the printer.
    assert.equal(state({mode: "auto"}, 60), "ON (idle)");
    assert.equal(state({mode: "auto"}, 80), "HEATING");
    assert.equal(state({mode: "auto", chamber_temp: 41}, 80), "ON (idle)");
    assert.equal(state({mode: "auto"}), "ON (idle)");
    assert.equal(state({mode: "dry", is_running: false}), "ON (idle)");
    assert.equal(state({mode: "dry", is_running: true}), "HEATING");
});

test("the controls stay usable until the backend gives up the printer link", () => {
    const {model} = build({printer_state: 4});
    assert.equal(model.controlsEnabled(), true);
    assert.equal(model.printerLinkReady(), true);

    model.applyState({locked: true, last_safety_reason: "printer_link"});
    assert.equal(model.controlsEnabled(), false);
    assert.equal(model.printerLinkReady(), false);
});

test("arming the interlock does not reconnect the device", () => {
    const page = build({mode: "dry"});
    page.model.prepareDrying();
    page.model.prepareDryingParkedConfirmed(true);
    page.model.confirmPrepareDrying();

    assert.deepEqual(page.commands, [["prepare_drying", {}]]);
    assert.equal(page.model.reconnectPending(), false);
    assert.equal(page.model.canStartDrying(), true);
    assert.equal(page.model.startDryingHint(), "");
});

test("the hint names the real reason why drying cannot start", () => {
    const off = build({mode: "dry", heater_on: false});
    assert.match(off.model.startDryingHint(), /^Turn Power on/);

    const pending = build({mode: "dry"});
    pending.model.selectPresetPla();
    assert.match(pending.model.startDryingHint(), /^Reading the settings back/);

    const hot = build({mode: "dry"}, 55);
    assert.match(hot.model.startDryingHint(), /still hot/);
});

test("one notice tells what became of a print started while drying", () => {
    const page = build();
    const shown = () => page.notices.filter((notice) => !notice.removed);
    for (const [result, text] of [
        ["refused", /^Print not started/],
        ["cancelling", /is being cancelled/],
        ["failed", /could not be cancelled/]
    ]) {
        page.model.onDataUpdaterPluginMessage("pandabreath", {
            kind: "print_blocked",
            result
        });
        assert.equal(shown().length, 1);
        assert.match(shown()[0].text, text);
    }
});
