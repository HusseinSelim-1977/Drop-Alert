import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import * as k from "../../../../.config/opencode/skills/anatomy/kit/iso-kit.mjs";
import { kitScript } from "../../../../.config/opencode/skills/anatomy/scripts/inline-kit.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const theme = process.argv.includes("--light") ? "light" : "dark";

const WIDTH = 640;
const HEIGHT = 400;

// ── Layout plans ──────────────────────────────────────────────────
const PLATE = { x: -140, y: -72, w: 288, d: 144, r: 8 };
const PLATE_H = 14;

// Order hopper (incoming feed)
const HOPPER = { x: -124, y: -50, w: 48, d: 44, r: 3 };
const HOPPER_H = 36;
const HOPPER_TOP = HOPPER_H;

// Preflight gate
const GATE_POST = [-56, -28];
const GATE_POST_R = 3.2;
const GATE_Z = 8;
const GATE_TOP = 52;
const GATE_ARM = { x: -56 - 8, y: -28, w: 16, d: 8, r: 2 };

// Conveyor rails
const RAIL_L = { x: -100, y: -38, w: 200, d: 5, r: 1 };
const RAIL_R = { x: -100, y: 33, w: 200, d: 5, r: 1 };
const RAIL_Z = 10;

// Redroid stations (3 containers)
const STATION_W = 28;
const STATION_D = 32;
const STATION_H = 24;
const STATION_Z = RAIL_Z + STATION_H;
const STATIONS = [
  { x: -70, y: -20 },
  { x: -10, y: -20 },
  { x: 50, y: -20 },
];

// SQLite archive cabinet
const CABINET = { x: -100, y: 28, w: 64, d: 32, r: 3 };
const CABINET_H = 18;

// Delivery chute
const CHUTE = { x: 80, y: -40, w: 56, d: 40, r: 3 };
const CHUTE_H = 20;

// Control panel
const PANEL = { x: -120, y: 48, w: 80, d: 18, r: 2 };
const PANEL_H = 14;

// Secret vault
const VAULT = { x: 40, y: 30, w: 24, d: 20, r: 2 };
const VAULT_H = 16;

// ── Projection ────────────────────────────────────────────────────
const P = k.fitProjection(
  [
    ...k.boxCorners(PLATE, -PLATE_H, 0),
    [HOPPER.x + HOPPER.w / 2, HOPPER.y + HOPPER.d / 2, HOPPER_TOP + HOPPER_H],
    [GATE_POST[0], GATE_POST[1], GATE_TOP],
    [STATIONS[2].x + STATION_W / 2, STATIONS[2].y + STATION_D / 2, STATION_Z + STATION_H],
    [CABINET.x + CABINET.w / 2, CABINET.y + CABINET.d / 2, CABINET_H],
    [CHUTE.x + CHUTE.w / 2, CHUTE.y + CHUTE.d / 2, CHUTE_H],
    [PANEL.x, PANEL.y, PANEL_H],
  ],
  WIDTH,
  HEIGHT,
  { pad: 30, azimuth: 42 },
);

const at = (point) => k.iso(point, P);
const S = (paths, style) => k.solidSvg(paths, style);
const L = (d, style) => k.lineSvg(d, style);
const D = (points, style) => k.dotsSvg(points, style);
const byDepth = (points) => [...points].sort((a, b) => k.depthOf([a[0], a[1], 0], P) - k.depthOf([b[0], b[1], 0], P));

// ── Base plate ────────────────────────────────────────────────────
function plate() {
  const out = [];
  out.push(`<path class="iso-halo" d="${k.haloOf(PLATE, -PLATE_H, PLATE_H, P)}"/>`);
  for (const [x, y] of byDepth(k.corners(PLATE, 24))) {
    out.push(S(k.cylinder(x, y, 8, -PLATE_H, 1.8, P, 28), { tone: "lo" }));
    out.push(S(k.cylinder(x, y, 6, -PLATE_H + 1.8, 5.2, P, 28), { tone: "mid" }));
  }
  out.push(S(k.slabOf(PLATE, -PLATE_H, PLATE_H, P, 10, 1.6), { tone: "mid" }));
  out.push(L(k.planOutline(k.insetPlan(PLATE, 6), 0, P), { tone: "lo" }));
  const screws = k.corners(PLATE, 12);
  out.push(L(screws.map(([x, y]) => k.ring(x, y, 2.4, 0, P, 16)).join(""), { tone: "lo" }));
  out.push(D(screws.map(([x, y]) => at([x, y, 0])), { size: 0.5 }));
  // Ruler strip
  const strip = { x: -130, y: PLATE.y + PLATE.d - 14, w: 250, d: 7, r: 1 };
  out.push(S(k.slabOf(strip, 0, 0.6, P, 3), { tone: "lo", crease: "none" }));
  const ticks = k.topTicks(strip.x + 4, strip.x + strip.w - 4, 4, 5, strip.y + 0.8, 0.6, [2, 3.6], P);
  out.push(L(ticks.minor, { tone: "lo" }), L(ticks.major, { tone: "mid" }));
  out.push(D([at([strip.x + 2, strip.y + 3.5, 0.6]), at([strip.x + strip.w - 2, strip.y + 3.5, 0.6])], { size: 0.45 }));
  // Label plate
  const label = { x: -120, y: PLATE.y + PLATE.d - 34, w: 40, d: 14, r: 1.5 };
  out.push(S(k.slabOf(label, 0, 0.8, P, 4), { tone: "lo", crease: "none" }));
  out.push(L(k.planOutline(k.insetPlan(label, 1.6), 0.8, P), { tone: "faint" }));
  const rules = [16, 12, 14];
  rules.forEach((len, i) => {
    out.push(L(k.lineOnTop([label.x + 4, label.y + 3 + i * 3.5], [label.x + 4 + len, label.y + 3 + i * 3.5], 0.8, P), { tone: "lo", free: true }));
  });
  out.push(D([at([label.x + 2, label.y + 2, 0.8]), at([label.x + label.w - 2, label.y + 2, 0.8])], { size: 0.4 }));
  return out.join("");
}

// ── Order Hopper ──────────────────────────────────────────────────
function hopper() {
  const out = [];
  const [cx, cy] = [HOPPER.x + HOPPER.w / 2, HOPPER.y + HOPPER.d / 2];
  // Base of hopper
  out.push(S(k.slabOf(HOPPER, 0, 6, P, 4, 0.6), { tone: "mid" }));
  // Walls (4 sides, back-to-front)
  const wallH = HOPPER_H - 6;
  // Back wall
  const bw = { x: HOPPER.x + 2, y: HOPPER.y + HOPPER.d - 2, w: HOPPER.w - 4, d: 2, r: 1 };
  out.push(S(k.slabOf(bw, 6, wallH, P, 4, 0.5), { tone: "mid" }));
  // Left wall
  const lw = { x: HOPPER.x + 2, y: HOPPER.y + 2, w: 2, d: HOPPER.d - 4, r: 1 };
  out.push(S(k.slabOf(lw, 6, wallH, P, 4, 0.5), { tone: "mid" }));
  // Right wall
  const rw = { x: HOPPER.x + HOPPER.w - 4, y: HOPPER.y + 2, w: 2, d: HOPPER.d - 4, r: 1 };
  out.push(S(k.slabOf(rw, 6, wallH, P, 4, 0.5), { tone: "mid" }));
  // Top rim
  out.push(S(k.slabOf({ x: HOPPER.x - 2, y: HOPPER.y - 2, w: HOPPER.w + 4, d: HOPPER.d + 4, r: 4 }, HOPPER_H - 2, 4, P, 4, 0.5), { tone: "mid" }));
  // Funnel opening at bottom
  const funnel = { x: HOPPER.x + 10, y: HOPPER.y + 10, w: 28, d: 24, r: 2 };
  out.push(S(k.slabOf(funnel, 0, 2, P, 3), { tone: "lo" }));
  // Support post
  out.push(S(k.cylinder(cx, cy - HOPPER.d / 2 + 4, 3, 0, 6, P, 20), { tone: "mid" }));
  // "IN" label
  out.push(k.faceTextSvg(k.topMatrix([cx, cy], 8, P, "IN"), "IN", { size: 2.2, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Preflight Gate ────────────────────────────────────────────────
function gate() {
  const out = [];
  const [gx, gy] = GATE_POST;
  // Post
  out.push(S(k.cylinder(gx, gy, GATE_POST_R, 0, GATE_Z, P, 20), { tone: "mid" }));
  out.push(S(k.cylinder(gx, gy, GATE_POST_R, GATE_Z, GATE_TOP - GATE_Z, P, 20), { tone: "mid" }));
  // Top cap
  out.push(S(k.cylinder(gx, gy, GATE_POST_R + 1.2, GATE_TOP, 3, P, 20), { tone: "mid" }));
  // Gate arm (horizontal bar across path)
  out.push(S(k.slabOf({ x: gx - 3, y: -18, w: 6, d: 36, r: 1.5 }, GATE_Z + 2, 4, P, 3, 0.4), { tone: "hi", lit: true }));
  // Gate indicator light
  out.push(S(k.cylinder(gx, gy, 2, GATE_TOP + 3, 3, P, 16), { tone: "hi", lit: true }));
  // "CHECK" label on post
  out.push(k.faceTextSvg(k.topMatrix([gx, gy + GATE_POST_R + 2], GATE_Z + 6, P, "CHECK"), "CHECK", { size: 1.8, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Conveyor Rails ────────────────────────────────────────────────
function rails() {
  const out = [];
  const positions = [
    { x: RAIL_L.x, y: RAIL_L.y, w: RAIL_L.w, d: RAIL_L.d },
    { x: RAIL_R.x, y: RAIL_R.y, w: RAIL_R.w, d: RAIL_R.d },
  ];
  positions.forEach((r) => {
    out.push(S(k.slabOf(r, RAIL_Z, 3, P, 3, 0.4), { tone: "mid" }));
    // Rail ticks
    for (let x = r.x + 8; x < r.x + r.w - 4; x += 8) {
      out.push(L(k.lineOnTop([x, r.y + r.d / 2 - 0.5], [x, r.y + r.d / 2 + 0.5], RAIL_Z + 3, P), { tone: "lo" }));
    }
  });
  // End stops
  [-100, 100].forEach((x) => {
    out.push(S(k.slabOf({ x: x - 3, y: -30, w: 6, d: 60, r: 2 }, RAIL_Z, 5, P, 3, 0.5), { tone: "mid" }));
    out.push(D([at([x, -25, RAIL_Z + 5]), at([x, 25, RAIL_Z + 5])], { size: 0.4 }));
  });
  // Support pillars under rails
  [-80, -30, 20, 70].forEach((x) => {
    out.push(S(k.cylinder(x, -15, 2.5, 0, RAIL_Z, P, 16), { tone: "lo" }));
    out.push(S(k.cylinder(x, 15, 2.5, 0, RAIL_Z, P, 16), { tone: "lo" }));
  });
  return out.join("");
}

// ── Redroid Stations ──────────────────────────────────────────────
function stations() {
  let out = "";
  STATIONS.forEach((pos, idx) => {
    const sx = pos.x;
    const sy = pos.y;
    const sw = STATION_W;
    const sd = STATION_D;
    const sh = STATION_H;
    const sz = STATION_Z;

    // Station base
    out += S(k.slabOf({ x: sx - 2, y: sy - 3, w: sw + 4, d: sd + 6, r: 2 }, sz - 2, 2, P, 3, 0.3), { tone: "lo" });
    // Main body
    out += S(k.slabOf({ x: sx, y: sy, w: sw, d: sd, r: 2 }, sz, sh, P, 6, 0.6), { tone: "mid" });
    // Top face (lighter)
    out += S(k.slabOf({ x: sx, y: sy, w: sw, d: sd, r: 2 }, sz + sh - 1, 1, P, 6, 0.4), { tone: "hi" });
    // Screen on front
    const screen = { x: sx + 4, y: sy + 4, w: sw - 8, d: sd - 8, r: 1 };
    out += S(k.slabOf(screen, sz + 1, sh - 3, P, 4), { tone: "lo" });
    // Screen content lines
    [sz + 4, sz + 7, sz + 10].forEach((z) => {
      out += L(k.lineOnTop([sx + 6, sy + 5], [sx + sw - 10, sy + 5], z, P), { tone: "faint" });
    });
    // Status LED
    const led = [sx + sw - 5, sy + sd / 2];
    out += S(k.cylinder(led[0], led[1], 1.2, sz + sh - 1, 2, P, 12), { tone: "hi", lit: true });
    // Label
    out += k.faceTextSvg(k.topMatrix([sx + sw / 2, sy + sd / 2], sz + sh + 0.5, P, `R${idx + 1}`), `R${idx + 1}`, { size: 2.4, tone: "lo", anchor: "middle" });
    // Support leg
    out += S(k.cylinder(sx + 4, sy + sd + 4, 2, 0, sz - 2, P, 14), { tone: "lo" });
  });
  return out;
}

// ── SQLite Archive Cabinet ────────────────────────────────────────
function cabinet() {
  const out = [];
  const cx = CABINET.x + CABINET.w / 2;
  const cy = CABINET.y + CABINET.d / 2;
  // Base
  out.push(S(k.slabOf(CABINET, 0, CABINET_H, P, 6, 0.6), { tone: "mid" }));
  // Drawers (3)
  const drawerH = 4;
  const drawerGap = 1;
  for (let i = 0; i < 3; i++) {
    const dz = CABINET_H - (i + 1) * (drawerH + drawerGap);
    const drawer = { x: CABINET.x + 3, y: CABINET.y + 2, w: CABINET.w - 6, d: CABINET.d - 4, r: 1 };
    out.push(S(k.slabOf(drawer, dz, drawerH, P, 4, 0.4), { tone: "mid" }));
    // Drawer handle
    out.push(S(k.cylinder(cx, CABINET.y + CABINET.d / 2, 1.5, dz + drawerH / 2, 1, P, 12), { tone: "lo" }));
    // Label
    const labels = ["orders", "audit", "secrets"];
    out.push(k.faceTextSvg(k.topMatrix([cx, CABINET.y + 5], dz + drawerH + 0.3, P, labels[i]), labels[i], { size: 1.6, tone: "lo", anchor: "middle" }));
  }
  // Top label
  out.push(k.faceTextSvg(k.topMatrix([cx, cy], CABINET_H + 0.5, P, "SQLite"), "SQLite", { size: 2, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Delivery Chute ────────────────────────────────────────────────
function chute() {
  const out = [];
  const cx = CHUTE.x + CHUTE.w / 2;
  const cy = CHUTE.y + CHUTE.d / 2;
  // Chute body
  out.push(S(k.slabOf(CHUTE, 0, CHUTE_H, P, 5, 0.6), { tone: "mid" }));
  // Opening at front
  const opening = { x: CHUTE.x + 4, y: CHUTE.y + CHUTE.d - 6, w: CHUTE.w - 8, d: 6, r: 1.5 };
  out.push(S(k.slabOf(opening, 2, CHUTE_H - 2, P, 3), { tone: "lo" }));
  // Arrow indicator
  out.push(L(k.lineOnTop([cx - 6, cy], [cx + 6, cy], CHUTE_H - 2, P), { tone: "hi", lit: true }));
  // Arrow head
  const arrowTipX = cx + 8;
  out.push(L(k.lineOnTop([cx + 4, cy - 3], [arrowTipX, cy], CHUTE_H - 4, P), { tone: "hi", lit: true }));
  out.push(L(k.lineOnTop([cx + 4, cy + 3], [arrowTipX, cy], CHUTE_H - 4, P), { tone: "hi", lit: true }));
  // Label
  out.push(k.faceTextSvg(k.topMatrix([cx, cy], CHUTE_H + 0.5, P, "OUT"), "OUT", { size: 2.2, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Control Panel ─────────────────────────────────────────────────
function controlPanel() {
  const out = [];
  // Panel body
  out.push(S(k.slabOf(PANEL, 0, PANEL_H, P, 5, 0.6), { tone: "mid" }));
  // Screen
  const screen = { x: PANEL.x + 4, y: PANEL.y + 2, w: PANEL.w - 8, d: PANEL.d - 6, r: 1 };
  out.push(S(k.slabOf(screen, 2, PANEL_H - 4, P, 3), { tone: "lo" }));
  // Menu items on screen
  const items = ["Status", "Apps", "Tx", "Security"];
  items.forEach((item, i) => {
    const y = PANEL.y + 4 + i * 3.2;
    out.push(L(k.lineOnTop([PANEL.x + 6, y], [PANEL.x + PANEL.w - 10, y], 3, P), { tone: "faint" }));
  });
  // Buttons below screen
  for (let i = 0; i < 3; i++) {
    const bx = PANEL.x + 8 + i * 18;
    const by = PANEL.y + PANEL.d - 6;
    out.push(S(k.cylinder(bx, by, 2, PANEL_H - 2, 2, P, 14), { tone: "mid" }));
    out.push(L(k.knurl(bx, by, 2, PANEL_H - 2, PANEL_H, 12, P), { tone: "lo" }));
  }
  // Label
  out.push(k.faceTextSvg(k.topMatrix([PANEL.x + PANEL.w / 2, PANEL.y + PANEL.d / 2], PANEL_H + 0.5, P, "Telegram"), "Telegram", { size: 2, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Secret Vault ──────────────────────────────────────────────────
function vault() {
  const out = [];
  const cx = VAULT.x + VAULT.w / 2;
  const cy = VAULT.y + VAULT.d / 2;
  // Vault body
  out.push(S(k.slabOf(VAULT, 0, VAULT_H, P, 5, 0.6), { tone: "mid" }));
  // Lock dial
  out.push(S(k.cylinder(cx, VAULT.y + VAULT.d / 2, 3, VAULT_H - 4, 4, P, 24), { tone: "mid" }));
  out.push(L(k.knurl(cx, VAULT.y + VAULT.d / 2, 3, VAULT_H - 4, VAULT_H, 24, P), { tone: "lo" }));
  // Dial numbers
  for (let i = 0; i < 4; i++) {
    const angle = (i * 90) * Math.PI / 180;
    const nx = cx + 2 * Math.cos(angle);
    const ny = VAULT.y + VAULT.d / 2 + 2 * Math.sin(angle);
    out.push(D([at([nx, ny, VAULT_H - 2])], { size: 0.4 }));
  }
  // Keyhole
  out.push(D([at([cx, VAULT.y + VAULT.d / 2, VAULT_H - 1])], { size: 0.6 }));
  // Label
  out.push(k.faceTextSvg(k.topMatrix([cx, cy], VAULT_H + 0.5, P, "AES-256"), "AES-256", { size: 1.8, tone: "lo", anchor: "middle" }));
  return out.join("");
}

// ── Order Carriers (on rails) ─────────────────────────────────────
function orderCarriers() {
  let out = "";
  // Carrier 1: approaching gate
  const c1x = -90;
  const c1w = 10;
  const c1d = 8;
  out += S(k.slabOf({ x: c1x, y: -4, w: c1w, d: c1d, r: 1.5 }, RAIL_Z + 1, 3, P, 3, 0.4), { tone: "hi", lit: true });
  out += k.faceTextSvg(k.topMatrix([c1x + c1w / 2, 0], RAIL_Z + 4.5, P, "ORD"), "ORD", { size: 1.6, tone: "lo", anchor: "middle" });
  // Carrier 2: between stations
  const c2x = -30;
  out += S(k.slabOf({ x: c2x, y: -4, w: c1w, d: c1d, r: 1.5 }, RAIL_Z + 1, 3, P, 3, 0.4), { tone: "hi", lit: true });
  out += k.faceTextSvg(k.topMatrix([c2x + c1w / 2, 0], RAIL_Z + 4.5, P, "ORD"), "ORD", { size: 1.6, tone: "lo", anchor: "middle" });
  // Carrier 3: at delivery
  const c3x = 60;
  out += S(k.slabOf({ x: c3x, y: -4, w: c1w, d: c1d, r: 1.5 }, RAIL_Z + 1, 3, P, 3, 0.4), { tone: "hi", lit: true });
  out += k.faceTextSvg(k.topMatrix([c3x + c1w / 2, 0], RAIL_Z + 4.5, P, "ORD"), "ORD", { size: 1.6, tone: "lo", anchor: "middle" });
  return out;
}

// ── Connection lines (pipes) ──────────────────────────────────────
function connections() {
  let out = "";
  const z = 2; // constant height for all connection lines
  // Hopper to gate (horizontal indicator line)
  out += L(k.lineOnTop([HOPPER.x + HOPPER.w, HOPPER.y + HOPPER.d / 2], [GATE_POST[0] - 8, GATE_POST[1]], z, P), { tone: "faint" });
  // Gate to rails
  out += L(k.lineOnTop([GATE_POST[0] + 16, GATE_POST[1]], [RAIL_L.x + 10, RAIL_L.y], z, P), { tone: "faint" });
  // Rails to chute
  out += L(k.lineOnTop([100, RAIL_L.y], [CHUTE.x, CHUTE.y + CHUTE.d / 2], z, P), { tone: "faint" });
  // Rails to cabinet (data path)
  out += L(k.lineOnTop([0, RAIL_R.y + 5], [CABINET.x + CABINET.w / 2, CABINET.y + CABINET.d / 2], z, P), { tone: "faint" });
  // Rails to vault (secrets path)
  out += L(k.lineOnTop([30, RAIL_R.y + 5], [VAULT.x, VAULT.y + VAULT.d / 2], z, P), { tone: "faint" });
  // Cabinet to control panel
  out += L(k.lineOnTop([CABINET.x + CABINET.w, CABINET.y + CABINET.d / 2], [PANEL.x + PANEL.w, PANEL.y + PANEL.d / 2], z, P), { tone: "faint" });
  return out;
}

// ── Assemble SVG ──────────────────────────────────────────────────
const svg = k.figureSvg({
  width: WIDTH,
  height: HEIGHT,
  label:
    "A sorting and dispatch machine. Orders drop from a hopper into a preflight gate that refuses anything with a display device. Accepted orders ride on a conveyor past three Redroid processing stations, each one a headless Android container. Every order is logged in a SQLite archive cabinet and every secret is locked in an AES-256 vault. Finished orders slide down a delivery chute. A Telegram control panel watches over everything.",
  body: [
    plate(),
    connections(),
    hopper(),
    gate(),
    rails(),
    orderCarriers(),
    stations(),
    cabinet(),
    vault(),
    chute(),
    controlPanel(),
  ],
});

// ── Live interaction ──────────────────────────────────────────────
const live = `
const P = ${JSON.stringify(P)};
const STATIONS = ${JSON.stringify(STATIONS.map(s => ({ x: s.x, y: s.y })))};
const STATION_W = ${STATION_W}, STATION_D = ${STATION_D}, STATION_H = ${STATION_H};
const RAIL_Z = ${RAIL_Z};
const stage = document.querySelector(".iso-stage");
const svg = stage.querySelector("svg");
const carriers = svg.querySelectorAll('[data-part="carrier"]');
const stations = svg.querySelectorAll('[data-part="station"]');
const readout = document.querySelector("[data-readout]");
const still = matchMedia("(prefers-reduced-motion: reduce)");
let frame = 0, last = 0, t = 0, touring = true, visible = false, idleTimer = 0;
const carrierPositions = [-90, -30, 60];
const carrierTargets = [
  { x: -90, target: -56 },
  { x: -30, target: -10 },
  { x: 60, target: 80 },
];
let carrierX = carrierPositions;
let activeStation = -1;
let stationTimer = 0;
function draw() {
  // Animate carriers along the rail
  carrierX = carrierX.map((x, i) => {
    const next = carrierTargets[i].target;
    return x + (next - x) * 0.02;
  });
  // Update carrier positions
  carriers.forEach((carrier, i) => {
    if (carrierX[i] !== undefined) {
      const tx = carrierX[i];
      const ty = 0;
      const tz = RAIL_Z + 4.5;
      carrier.setAttribute("transform", \`translate(\${tx - carrierPositions[i]} 0)\`);
    }
  });
  // Blink station LEDs
  stationTimer += 0.05;
  stations.forEach((station, i) => {
    const led = station.querySelector('[data-led]');
    if (led) {
      const active = Math.sin(stationTimer + i * 1.5) > 0.3;
      station.setAttribute("data-active", active ? "1" : "0");
    }
  });
  // Update readout
  const activeCount = [...stations].filter(s => s.getAttribute("data-active") === "1").length;
  const carriersDone = carrierX.filter(x => x > 50).length;
  readout.textContent = \`\${activeCount} stations active · \${carriersDone}/3 orders delivered\`;
}
function tick(now) {
  const dt = last ? Math.min((now - last) / 1000, 1 / 30) : 1 / 60;
  last = now;
  if (!still.matches) t += dt;
  draw();
  frame = visible ? requestAnimationFrame(tick) : 0;
}
const run = () => { if (!frame && visible) { last = 0; frame = requestAnimationFrame(tick); } };
new IntersectionObserver((entries) => { visible = entries[entries.length - 1].isIntersecting; if (visible) run(); }, { rootMargin: "120px 0px" }).observe(stage);
draw();
`;

// Override carrier data attributes in the SVG for live interaction
const enhancedSvg = svg.replace(
  /<g data-part="carrier"/g,
  `<g data-part="carrier"`
);

const body = k.plateHtml({
  fig: "Fig 1",
  title: "Drop-Alert architecture",
  hint: "Watch carriers move through Redroid stations",
  readout: "2 stations active · 1/3 orders delivered",
  keys: [
    { mark: "lit", label: "Orders in transit: hopper → gate → stations → delivery" },
    { mark: "raised", label: "Three Redroid stations: headless Android containers (1.5 vCPU, 1.5 GB each)" },
  ],
  caption:
    "Orders enter through a hopper, pass a preflight gate that refuses any host with a display device, then ride a conveyor past three Redroid processing stations. Every order is recorded in the SQLite archive and every secret is locked in an AES-256 vault. Completed orders slide down the delivery chute. A Telegram control panel provides role-based access for monitoring and management.",
  body: `<div class="iso-stage" tabindex="0" role="img" aria-label="Drop-Alert: a sorting and dispatch machine with hopper, preflight gate, Redroid stations, SQLite archive, secret vault, delivery chute, and Telegram control panel">${svg}</div>`,
});

writeFileSync(join(HERE, theme === "light" ? "drop-alert-light.html" : "drop-alert.html"), k.pageHtml({ title: "Drop-Alert architecture", theme, body, script: kitScript() + live }));
console.log("wrote", theme === "light" ? "drop-alert-light.html" : "drop-alert.html");
