const TAU = Math.PI * 2;
const FONT_STACK = 'Inter, ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';

export class ClockStageCanvas {
  #canvas;
  #ctx;
  #lastPaintKey = "";
  #lastModel = null;
  #resizeObserver = null;

  constructor(canvas) {
    this.#canvas = canvas;
    this.#ctx = canvas.getContext("2d");
    if (typeof ResizeObserver === "function") {
      this.#resizeObserver = new ResizeObserver(() => {
        this.#lastPaintKey = "";
        if (this.#lastModel) this.render(this.#lastModel);
      });
      this.#resizeObserver.observe(canvas);
    }
  }

  invalidate() {
    this.#lastPaintKey = "";
  }

  render(model) {
    this.#lastModel = model;
    const width = Math.max(1, Math.floor(this.#canvas.clientWidth));
    const height = Math.max(1, Math.floor(this.#canvas.clientHeight));
    const dpr = Math.min(3, Math.max(1, window.devicePixelRatio || 1));
    const paintKey = buildPaintKey(model, width, height, dpr);
    if (paintKey === this.#lastPaintKey) return;
    this.#lastPaintKey = paintKey;

    const targetW = Math.round(width * dpr);
    const targetH = Math.round(height * dpr);
    if (this.#canvas.width !== targetW || this.#canvas.height !== targetH) {
      this.#canvas.width = targetW;
      this.#canvas.height = targetH;
    }

    const ctx = this.#ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const pad = Math.max(14, Math.min(width, height) * 0.045);
    const innerX = pad;
    const innerY = pad;
    const innerW = Math.max(1, width - pad * 2);
    const innerH = Math.max(1, height - pad * 2);
    const displayPct = Math.max(0.1, Math.min(1.0, (Number(model.text_scale_pct) || 100) / 100));

    if (model.display_mode === "clock_timer") {
      const sideBySide = innerW >= innerH * 1.05;
      const gap = Math.max(18, Math.min(innerW, innerH) * 0.045);
      if (sideBySide) {
        const paneW = Math.max(1, (innerW - gap) / 2);
        drawFaceInBox(ctx, model.clock, innerX, innerY, paneW, innerH, displayPct);
        drawDivider(
          ctx,
          innerX + paneW + gap / 2,
          innerY + innerH * 0.14,
          innerX + paneW + gap / 2,
          innerY + innerH * 0.86,
        );
        drawFaceInBox(
          ctx,
          model.timer,
          innerX + paneW + gap,
          innerY,
          paneW,
          innerH,
          displayPct,
        );
      } else {
        const paneH = Math.max(1, (innerH - gap) / 2);
        drawFaceInBox(ctx, model.clock, innerX, innerY, innerW, paneH, displayPct);
        drawDivider(
          ctx,
          innerX + innerW * 0.14,
          innerY + paneH + gap / 2,
          innerX + innerW * 0.86,
          innerY + paneH + gap / 2,
        );
        drawFaceInBox(
          ctx,
          model.timer,
          innerX,
          innerY + paneH + gap,
          innerW,
          paneH,
          displayPct,
        );
      }
      return;
    }

    const singleFace = model.display_mode === "timer" ? model.timer : model.clock;
    drawFaceInBox(ctx, singleFace, innerX, innerY, innerW, innerH, displayPct);
  }
}

function buildPaintKey(model, width, height, dpr) {
  const faceKey = (face) => {
    if (!face) return "";
    const sector = face.duration_sector || {};
    return [
      face.mode,
      face.analog_style,
      face.primary_text,
      face.seconds_text,
      face.secondary_text,
      face.overrun,
      Math.round((face.hour_angle || 0) * 10),
      Math.round((face.minute_angle || 0) * 10),
      Math.round((face.second_angle || 0) * 10),
      Boolean(sector.visible),
      Boolean(sector.show_remaining),
      Boolean(sector.show_overrun),
      Math.round((sector.end_angle || 0) * 10),
      Math.round((sector.current_angle || 0) * 10),
    ].join("|");
  };
  return [
    width,
    height,
    dpr,
    model.display_mode,
    model.text_scale_pct,
    faceKey(model.clock),
    faceKey(model.timer),
  ].join("::");
}

function drawDivider(ctx, x1, y1, x2, y2) {
  ctx.save();
  ctx.strokeStyle = "rgba(255, 255, 255, 0.16)";
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x2, y2);
  ctx.stroke();
  ctx.restore();
}

function drawFaceInBox(ctx, face, x, y, width, height, displayPct) {
  if (!face) return;
  if (face.mode === "analog") {
    const diameter = Math.max(24, Math.min(width, height) * displayPct);
    drawAnalogDial(
      ctx,
      face,
      x + width / 2,
      y + height / 2,
      diameter,
    );
    return;
  }
  if (face.mode === "analog_digital") {
    const ratio = 1.24;
    const diameter = Math.max(24, Math.min(width, height / ratio) * displayPct);
    const totalH = diameter * ratio;
    const topY = y + (height - totalH) / 2;
    drawAnalogDial(ctx, face, x + width / 2, topY + diameter / 2, diameter);
    const digitalTop = topY + diameter * 1.02;
    const digitalH = Math.max(18, totalH - diameter * 1.02);
    drawDigitalReadout(ctx, face, x, digitalTop, width, digitalH, 1.0);
    return;
  }
  drawDigitalReadout(ctx, face, x, y, width, height, displayPct);
}

function drawDigitalReadout(ctx, face, x, y, width, height, displayPct) {
  const primary = String(face.primary_text || "");
  if (!primary) return;
  const seconds = String(face.seconds_text || "");
  const secondary = String(face.secondary_text || "");
  const hasSide = Boolean(seconds || secondary);

  ctx.save();
  const basePx = 100;
  const secondsRatio = 0.54;
  const secondaryRatio = seconds ? 0.22 : 0.28;
  const gapRatio = hasSide ? 0.055 : 0;

  ctx.font = `700 ${basePx}px ${FONT_STACK}`;
  const primaryMeasure = ctx.measureText(primary).width;

  let sideMeasure = 0;
  if (seconds) {
    ctx.font = `650 ${Math.round(basePx * secondsRatio)}px ${FONT_STACK}`;
    sideMeasure = Math.max(sideMeasure, ctx.measureText(seconds).width);
  }
  if (secondary) {
    ctx.font = `650 ${Math.round(basePx * secondaryRatio)}px ${FONT_STACK}`;
    sideMeasure = Math.max(sideMeasure, ctx.measureText(secondary).width);
  }

  const unitWidth = Math.max(1, primaryMeasure + basePx * gapRatio + sideMeasure);
  const unitHeight = basePx * 1.08;
  const maxPx = Math.min((width * basePx) / unitWidth, (height * basePx) / unitHeight);
  const primaryPx = Math.max(14, Math.floor(maxPx * displayPct));
  const secondsPx = Math.max(10, Math.round(primaryPx * secondsRatio));
  const secondaryPx = Math.max(9, Math.round(primaryPx * secondaryRatio));
  const gapPx = hasSide ? Math.round(primaryPx * gapRatio) : 0;

  ctx.font = `700 ${primaryPx}px ${FONT_STACK}`;
  const actualPrimaryW = ctx.measureText(primary).width;
  let actualSecondsW = 0;
  let actualSecondaryW = 0;
  if (seconds) {
    ctx.font = `650 ${secondsPx}px ${FONT_STACK}`;
    actualSecondsW = ctx.measureText(seconds).width;
  }
  if (secondary) {
    ctx.font = `650 ${secondaryPx}px ${FONT_STACK}`;
    actualSecondaryW = ctx.measureText(secondary).width;
  }
  const actualSideW = Math.max(actualSecondsW, actualSecondaryW);

  const totalW = actualPrimaryW + gapPx + actualSideW;
  const startX = x + (width - totalW) / 2;
  const sideRightX = startX + totalW;
  const baselineY = y + height / 2 + primaryPx * 0.34;
  const color = face.overrun ? "#ff5555" : "#ffffff";

  ctx.fillStyle = color;
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  ctx.font = `700 ${primaryPx}px ${FONT_STACK}`;
  ctx.fillText(primary, startX, baselineY);

  if (seconds) {
    ctx.fillStyle = face.overrun
      ? "rgba(255, 85, 85, 0.72)"
      : "rgba(255, 255, 255, 0.58)";
    ctx.textAlign = "right";
    ctx.font = `650 ${secondsPx}px ${FONT_STACK}`;
    ctx.fillText(seconds, sideRightX, baselineY);
  }

  if (secondary) {
    ctx.fillStyle = "#aeb8c2";
    ctx.textAlign = "right";
    ctx.font = `650 ${secondaryPx}px ${FONT_STACK}`;
    const secondaryBaselineY = seconds
      ? baselineY - secondsPx * 0.86
      : baselineY - primaryPx * 0.04;
    ctx.fillText(secondary, sideRightX, secondaryBaselineY);
  }
  ctx.restore();
}

// Match the desktop ClockDial coordinate space, regardless of size and pixel density.
const CLASSIC = {
  ink: "#ffffff", minuteInk: "#9aa8bc",
  markTop: 50, labelRadius: 350, labelSize: 100,
  hourLength: 30, quarterLength: 30, hourWidth: 14, minuteLength: 20,
};
const SIGNATURE = {
  ink: "#172331", minuteInk: "#718090",
  markTop: 87, labelRadius: 308, labelSize: 60,
  hourLength: 34, quarterLength: 48, hourWidth: 7, minuteLength: 16,
};

const SIGNATURE_HOUR = new Path2D("M500 279 L510 317 L514 500 L510 539 L490 539 L486 500 L490 317 Z");
const SIGNATURE_MINUTE = new Path2D("M500 173 L506 209 L509 500 L506 546 L494 546 L491 500 L494 209 Z");

function drawAnalogDial(ctx, face, cx, cy, size) {
  if (size <= 4) return;
  const classic = face.analog_style === "classic";
  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(size / 1000, size / 1000);
  ctx.translate(-500, -500);

  if (classic) {
    circle(ctx, 498, "#111215", "#888d95", 4);
  } else {
    drawSignatureRings(ctx);
  }
  drawSector(ctx, face.duration_sector);
  drawMarkings(ctx, classic ? CLASSIC : SIGNATURE);
  if (classic) {
    drawClassicHands(ctx, face);
  } else {
    drawSignatureHands(ctx, face);
  }
  ctx.restore();
}

function circle(ctx, radius, fill, stroke, width) {
  ctx.beginPath();
  ctx.arc(500, 500, radius, 0, TAU);
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  if (stroke) {
    ctx.strokeStyle = stroke;
    ctx.lineWidth = width;
    ctx.stroke();
  }
}

function drawSignatureRings(ctx) {
  const rim = ctx.createLinearGradient(500, 6, 500, 994);
  rim.addColorStop(0, "#f5f8fb");
  rim.addColorStop(0.23, "#ffffff");
  rim.addColorStop(0.54, "#b5c2ce");
  rim.addColorStop(0.78, "#f9fbff");
  rim.addColorStop(1, "#8897a5");
  circle(ctx, 492.5, rim, "#677583", 3);
  circle(ctx, 471.5, "#d4dee7", "#f9fbfd", 5);
  circle(ctx, 456.5, "#fbfdff", "#9faebb", 3);

  const dial = ctx.createRadialGradient(403, 386, 0, 500, 500, 446);
  dial.addColorStop(0, "#ffffff");
  dial.addColorStop(0.67, "#fbfcfe");
  dial.addColorStop(1, "#e3eaf0");
  circle(ctx, 446, dial, "#d6dfe7", 2);
  circle(ctx, 244, null, "#2a374619", 2);
  circle(ctx, 77, null, "#2a374620", 2);
}

function drawSector(ctx, sector) {
  if (!sector?.visible) return;
  const overrun = sector.show_overrun;
  const start = (sector.current_angle - 90) * TAU / 360;
  const end = (sector.end_angle - 90) * TAU / 360;
  ctx.beginPath();
  ctx.arc(500, 500, 236, start, end, overrun);
  ctx.lineCap = "butt";
  ctx.lineWidth = 272;
  ctx.strokeStyle = overrun ? "#ff484859" : "#2dc06940";
  ctx.stroke();
}

// Rounded strokes extend half a line width past each endpoint.
function roundBar(ctx, x, top, bottom, width, color) {
  ctx.beginPath();
  ctx.moveTo(x, top + width / 2);
  ctx.lineTo(x, bottom - width / 2);
  ctx.lineCap = "round";
  ctx.lineWidth = width;
  ctx.strokeStyle = color;
  ctx.stroke();
}

function drawMarkings(ctx, dial) {
  ctx.save();
  ctx.translate(500, 500);
  const top = dial.markTop - 500;
  for (let i = 0; i < 60; i += 1) {
    const hour = i % 5 === 0;
    const quarter = i % 15 === 0;
    const length = quarter ? dial.quarterLength : hour ? dial.hourLength : dial.minuteLength;
    const width = hour ? dial.hourWidth * (quarter ? 1.2 : 1) : 4;
    roundBar(ctx, 0, top, top + length, width, hour ? dial.ink : dial.minuteInk);
    ctx.rotate(TAU / 60);
  }
  ctx.restore();

  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillStyle = dial.ink;
  ctx.font = `600 ${dial.labelSize}px ${FONT_STACK}`;
  for (let n = 1; n <= 12; n += 1) {
    const angle = n * TAU / 12;
    ctx.fillText(
      String(n),
      500 + Math.sin(angle) * dial.labelRadius,
      500 - Math.cos(angle) * dial.labelRadius,
    );
  }
}

function rotateHand(ctx, degrees) {
  ctx.translate(500, 500);
  ctx.rotate(degrees * TAU / 360);
  ctx.translate(-500, -500);
}

function drawClassicHands(ctx, face) {
  const hand = (angle, length, width, color) => {
    ctx.save();
    rotateHand(ctx, angle);
    roundBar(ctx, 500, 500 - length, 500, width, color);
    ctx.restore();
  };
  hand(face.hour_angle, 230, 36, CLASSIC.ink);
  hand(face.minute_angle, 360, 20, CLASSIC.ink);
  hand(face.second_angle, 420, 7.4, "#ff8278");
  circle(ctx, 20, "#ff8278");
}

function drawSignatureHands(ctx, face) {
  const hand = (angle, path) => {
    ctx.save();
    rotateHand(ctx, angle);
    ctx.fillStyle = "#202d3b";
    ctx.strokeStyle = "#101924";
    ctx.lineWidth = 2;
    ctx.fill(path);
    ctx.stroke(path);
    ctx.restore();
  };
  hand(face.hour_angle, SIGNATURE_HOUR);
  hand(face.minute_angle, SIGNATURE_MINUTE);

  ctx.save();
  rotateHand(ctx, face.second_angle);
  roundBar(ctx, 500, 137, 599, 5, "#d42435");
  ctx.translate(0, 100);
  circle(ctx, 10, "#d42435");
  ctx.restore();

  const cap = ctx.createLinearGradient(500, 471, 500, 529);
  cap.addColorStop(0, "#ffffff");
  cap.addColorStop(1, "#667883");
  circle(ctx, 27.5, cap, SIGNATURE.ink, 3);
  circle(ctx, 11, "#d42435", "#ffffff", 2);
}
