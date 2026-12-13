/**
 * tests/connection-banner.test.mjs -- tests for client/js/connection-banner.js
 * (Member 2).
 *
 * Run from the repository root (Node 18 or newer, nothing to install):
 *     node --test tests/connection-banner.test.mjs
 *
 * The banner only needs setAttribute() and textContent, so a tiny fake
 * element stands in for the DOM.
 */

import test from "node:test";
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import path from "node:path";

const { createConnectionBanner, statusLabel } = await import(
  pathToFileURL(path.resolve(import.meta.dirname, "../client/js/connection-banner.js")).href
);

function fakeElement() {
  const attributes = {};
  return {
    attributes,
    textContent: "",
    setAttribute: (name, value) => { attributes[name] = value; },
  };
}

test("labels for each status", () => {
  assert.equal(statusLabel("online"), "Online");
  assert.equal(statusLabel("offline"), "Offline. Waiting for the network...");
  assert.equal(statusLabel("connecting"), "Connecting...");
  assert.equal(statusLabel("connecting", true), "Reconnecting...");
  assert.equal(statusLabel("nonsense"), null);
});

test("starts offline, with accessibility attributes", () => {
  const el = fakeElement();
  const banner = createConnectionBanner(el);
  assert.equal(banner.getStatus(), "offline");
  assert.equal(el.attributes["data-status"], "offline");
  assert.equal(el.textContent, "Offline. Waiting for the network...");
  assert.equal(el.attributes.role, "status");
  assert.equal(el.attributes["aria-live"], "polite");
});

test("shows each status with its data-status for the CSS", () => {
  const el = fakeElement();
  const banner = createConnectionBanner(el);

  banner.setStatus("connecting");
  assert.equal(el.attributes["data-status"], "connecting");
  assert.equal(el.textContent, "Connecting...");

  banner.setStatus("online");
  assert.equal(el.attributes["data-status"], "online");
  assert.equal(el.textContent, "Online");
});

test("after having been online, connecting reads Reconnecting", () => {
  const el = fakeElement();
  const banner = createConnectionBanner(el);
  banner.setStatus("connecting");
  assert.equal(el.textContent, "Connecting...");     // first time
  banner.setStatus("online");
  banner.setStatus("offline");
  banner.setStatus("connecting");
  assert.equal(el.textContent, "Reconnecting...");
});

test("an unknown status is ignored", () => {
  const el = fakeElement();
  const banner = createConnectionBanner(el);
  banner.setStatus("online");
  banner.setStatus("exploded");
  banner.setStatus(undefined);
  assert.equal(banner.getStatus(), "online");
  assert.equal(el.textContent, "Online");
});

test("a missing element never crashes", () => {
  const banner = createConnectionBanner(null);
  banner.setStatus("online");
  banner.setStatus("offline");
  assert.equal(banner.getStatus(), "offline");
});

test("setting the same status again does not touch the element", () => {
  const el = fakeElement();
  const banner = createConnectionBanner(el);
  banner.setStatus("online");
  el.textContent = "changed by someone else";
  banner.setStatus("online");
  assert.equal(el.textContent, "changed by someone else");
});
