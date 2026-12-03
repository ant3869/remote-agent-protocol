import test from "node:test";
import assert from "node:assert/strict";
import {
  FRAME_NAMES,
  createAvatarScene,
  criticalFrameNames,
  frameForLevel,
  stateForResolved,
  frameForState,
  frameUrls,
  preloadFrames,
  moodFor,
} from "../../remote_agent_protocol/web_app/avatar/frame-avatar-scene.js";


test("ported Butler frame inventory includes expressions, visemes, and effects", () => {
  for (const name of [
    "base", "halfsmile", "smile", "confused", "lookup", "lookdown", "glow_eyes",
    "ah_small", "e_sound", "oh", "oo", "open", "grit", "fv",
    "eyes_mid_close", "eyes_closed", "eyes_closed_smile",
    "materialize_01", "materialize_13", "glitch_01", "glitch_07",
  ]) assert.ok(FRAME_NAMES.includes(name), name);
  assert.equal(new Set(FRAME_NAMES).size, FRAME_NAMES.length);
});


test("cold load is limited to common state and speech frames", () => {
  const critical = criticalFrameNames();

  assert.ok(critical.length < FRAME_NAMES.length / 2);
  for (const required of [
    "base", "eyes_closed", "lookup", "confused", "glow_eyes", "open", "oh", "e_sound", "ah_small",
  ]) assert.ok(critical.includes(required), required);
  assert.equal(critical.some((name) => name.startsWith("glitch_")), false);
  assert.equal(critical.some((name) => name.startsWith("materialize_")), false);
});


test("audio envelope levels use the source avatar viseme thresholds", () => {
  assert.equal(frameForLevel(0), "base");
  assert.equal(frameForLevel(0.054), "base");
  assert.equal(frameForLevel(0.055), "halfsmile");
  assert.equal(frameForLevel(0.2), "ah_small");
  assert.equal(frameForLevel(0.36), "e_sound");
  assert.equal(frameForLevel(0.52), "oh");
  assert.equal(frameForLevel(0.7), "open");
  assert.equal(frameForLevel(99), "open");
});


test("RAP controller states map onto reworked Butler states", () => {
  const expected = {
    idle: "idle", passive: "idle", sleeping: "sleeping", listening: "listening",
    transcribing: "thinking", thinking: "thinking", focused: "working",
    concerned: "waiting", happy: "completed", error: "failed", disconnected: "failed",
    speaking: "speaking",
  };
  for (const [input, output] of Object.entries(expected)) {
    assert.equal(stateForResolved(input), output, input);
  }
  assert.equal(frameForState("working"), "glow_eyes");
  assert.equal(frameForState("sleeping"), "eyes_closed");
});


function fakeBrowser(t, { failFrame = "" } = {}) {
  const original = {
    document: globalThis.document,
    Image: globalThis.Image,
    EventSource: globalThis.EventSource,
    requestAnimationFrame: globalThis.requestAnimationFrame,
    cancelAnimationFrame: globalThis.cancelAnimationFrame,
  };
  const context = {
    save() {}, restore() {}, translate() {}, rotate() {}, scale() {},
    drawImage() {}, clearRect() {},
  };
  const canvas = {
    width: 0, height: 0, removed: false,
    setAttribute() {}, getContext: () => context, remove() { this.removed = true; },
  };
  globalThis.document = {
    hidden: false,
    createElement: (name) => {
      assert.equal(name, "canvas");
      return canvas;
    },
  };
  globalThis.EventSource = class { close() {} };
  globalThis.Image = class {
    set src(value) {
      this.value = value;
      queueMicrotask(() => failFrame && value.includes(failFrame) ? this.onerror?.() : this.onload?.());
    }
  };
  globalThis.requestAnimationFrame = () => 1;
  globalThis.cancelAnimationFrame = () => {};
  t.after(() => Object.assign(globalThis, original));
  return canvas;
}

function fakeHost() {
  const classes = new Set();
  return {
    child: null,
    classList: {
      add: (value) => classes.add(value),
      remove: (...values) => values.forEach((value) => classes.delete(value)),
    },
    replaceChildren(value) { this.child = value; },
    hasClass: (value) => classes.has(value),
  };
}


test("scene creates, updates, and disposes its canvas lifecycle", async (t) => {
  const canvas = fakeBrowser(t);
  const host = fakeHost();
  const settings = { lipSync: false, effectiveReducedMotion: true };
  const scene = await createAvatarScene(host, settings);

  assert.equal(host.child, canvas);
  assert.equal(host.hasClass("avatar-frame-butler"), true);
  scene.update({ runtime: {}, resolved: { state: "focused" }, settings });
  assert.equal(scene.debug.getDiagnostics().state, "working");

  scene.dispose();
  assert.equal(canvas.removed, true);
  assert.equal(host.hasClass("avatar-frame-butler"), false);
});


test("critical frame failure rejects without leaving canvas mutations", async (t) => {
  const canvas = fakeBrowser(t, { failFrame: "base.webp" });
  const host = fakeHost();
  await assert.rejects(
    createAvatarScene(host, { lipSync: false, effectiveReducedMotion: true }),
    /Unable to load Butler frame: base/,
  );
  assert.equal(host.child, null);
  assert.equal(host.hasClass("avatar-frame-butler"), false);
  assert.equal(canvas.removed, false);
});


test("all frame URLs are same-origin RAP assets", () => {
  const urls = frameUrls();

  assert.deepEqual(Object.keys(urls), FRAME_NAMES);
  assert.ok(Object.values(urls).every((url) => url.startsWith("/assets/avatars/butler/runtime_512_v1/")));
  assert.ok(Object.values(urls).every((url) => url.includes("?v=20260920")));
  assert.ok(Object.values(urls).every((url) => !url.includes("4188")));
});

test("frame preload times out instead of leaving the companion blank forever", async () => {
  class NeverLoadingImage {
    set src(_value) {}
  }

  await assert.rejects(
    preloadFrames({ base: "/assets/avatars/butler/runtime_512_v1/base.webp" }, ["base"], NeverLoadingImage, 5),
    /Timed out loading Butler frame: base/,
  );
});


test("visual state names pass through, so the debug API can set them directly", () => {
  assert.equal(stateForResolved("working"), "working");
  assert.equal(stateForResolved("failed"), "failed");
  assert.equal(stateForResolved("nonsense"), "idle");
});


test("concern shows strongly even from a faint hint; neutral shows nothing", () => {
  const concern = moodFor({ name: "concerned", intensity: 0.3 });
  assert.equal(concern.frame, "confused");
  assert.ok(concern.strength >= 0.6, "a keyword-level hint must still read clearly");
  assert.ok(concern.tilt < 0 && concern.drop > 0 && concern.tint, "concern lowers, tilts and tints the head");
  assert.equal(moodFor({ name: "pleased", intensity: 0.45 }).frame, "halfsmile");
  assert.equal(moodFor({ name: "neutral", intensity: 0.2 }), null);
  assert.equal(moodFor(undefined), null);
});


test("working state pulses the eye glow over the base portrait", async (t) => {
  const canvas = fakeBrowser(t);
  const drawn = [];
  const context = canvas.getContext();
  context.drawImage = (image) => drawn.push(image.value);
  context.createLinearGradient = () => ({ addColorStop() {} });
  context.fillRect = () => {};
  let frameCallback = null;
  globalThis.requestAnimationFrame = (callback) => { frameCallback = callback; return 1; };
  globalThis.performance ??= { now: () => Date.now() };
  const host = fakeHost();
  const settings = { lipSync: false, effectiveReducedMotion: false };
  const scene = await createAvatarScene(host, settings);
  scene.update({ runtime: {}, resolved: { state: "focused" }, settings });

  let now = performance.now();
  for (let step = 0; step < 12; step += 1) {
    now += 40;
    const callback = frameCallback;
    frameCallback = null;
    callback?.(now);
  }
  const last = drawn.slice(-2);
  assert.equal(host.hasClass("avatar-live"), true, "the still fallback portrait must not sit behind a moving figure");
  scene.dispose();
  assert.equal(host.hasClass("avatar-live"), false);

  assert.ok(last[0].includes("base.webp"), last.join(", "));
  assert.ok(last[1].includes("glow_eyes.webp"), last.join(", "));
});


test("speaking without an envelope mouths the words of the reply", async (t) => {
  const canvas = fakeBrowser(t);
  const drawn = [];
  const context = canvas.getContext();
  context.drawImage = (image) => drawn.push(image.value);
  context.createLinearGradient = () => ({ addColorStop() {} });
  context.fillRect = () => {};
  let frameCallback = null;
  globalThis.requestAnimationFrame = (callback) => { frameCallback = callback; return 1; };
  globalThis.performance ??= { now: () => Date.now() };
  const host = fakeHost();
  // Reduced motion skips the materialize intro, which plays once the deferred
  // frames load and would otherwise cover the speech for a timing-dependent
  // stretch; mouth shapes are drawn either way.
  const settings = { lipSync: false, effectiveReducedMotion: true };
  const scene = await createAvatarScene(host, settings);
  scene.update({
    // Longer than the 1.2 s simulated below: past the end of the text the
    // scene falls back to random shapes, which may include a wide one.
    runtime: { speaking: true, speechId: "m1", speechText: "Oh, you two. ".repeat(4) },
    resolved: { state: "speaking" },
    settings,
  });

  let now = performance.now();
  for (let step = 0; step < 60; step += 1) {
    now += 20;
    const callback = frameCallback;
    frameCallback = null;
    callback?.(now);
  }
  scene.dispose();

  const names = drawn.map((url) => url.match(/\/(\w+)\.webp/)?.[1]);
  assert.ok(names.includes("oh"), names.join(","));
  assert.ok(names.includes("oo"), names.join(","));
  assert.ok(!names.includes("open"), "no syllable in the reply opens wide");
});


test("a concerned reply shows the reaction between syllables, one crisp frame per draw", async (t) => {
  const canvas = fakeBrowser(t);
  const drawn = [];
  const fills = [];
  const context = canvas.getContext();
  context.drawImage = (image) => drawn.push(image.value);
  context.createLinearGradient = () => ({ addColorStop() {} });
  context.fillRect = () => fills.push(String(context.fillStyle));
  let frameCallback = null;
  globalThis.requestAnimationFrame = (callback) => { frameCallback = callback; return 1; };
  globalThis.performance ??= { now: () => Date.now() };
  const settings = { lipSync: false, effectiveReducedMotion: true };
  const scene = await createAvatarScene(fakeHost(), settings);
  scene.update({
    runtime: { speaking: true, speechId: "m2", speechText: "I'm afraid it failed, sir. ".repeat(4) },
    resolved: { state: "speaking", emotion: { name: "concerned", intensity: 0.3 } },
    settings,
  });

  let now = performance.now();
  let draws = 0;
  for (let step = 0; step < 60; step += 1) {
    now += 20;
    const callback = frameCallback;
    frameCallback = null;
    if (callback) { callback(now); draws += 1; }
  }
  scene.dispose();

  const names = drawn.map((url) => url.match(/\/(\w+)\.webp/)?.[1]);
  assert.equal(drawn.length, draws, "no frame is blended over another");
  assert.ok(names.includes("confused"), names.join(","));
  assert.ok(!names.includes("base"), "the rest pose carries the concern while he talks");
  assert.ok(fills.some((style) => style.startsWith("rgba(255, 168, 64")), "concern warms the hologram");
});


test("Jess's frames come from her own set; the persona picks the set unless one is pinned", async () => {
  const { FRAME_SETS, fallbackImage } = await import("../../remote_agent_protocol/web_app/avatar/frame-avatar-scene.js");
  const { frameSetFor } = await import("../../remote_agent_protocol/web_app/avatar/persona-profiles.js");

  const jess = frameUrls(FRAME_SETS.jess.base, FRAME_SETS.jess.revision);
  assert.ok(Object.values(jess).every((url) => url.startsWith("/assets/avatars/jess/runtime_512_v1/")));
  assert.match(fallbackImage("jess"), /avatars\/jess\/runtime_512_v1\/base\.webp/);
  assert.match(fallbackImage("unknown"), /avatars\/butler\//);

  assert.equal(frameSetFor("persona", "Jess"), "jess");
  assert.equal(frameSetFor("persona", "Butler"), "butler");
  assert.equal(frameSetFor("persona", "Ada"), "butler");
  assert.equal(frameSetFor("butler", "Jess"), "butler");
  assert.equal(frameSetFor("jess", "Butler"), "jess");
});
