const SCAN_INTERVAL_MS = 220;
const DEDUPE_WINDOW_MS = 7000;
const REPEAT_GUARD_MS = 900;
const MAX_LINE_LENGTH = 240;
const MIN_LINE_LENGTH = 6;

const STRONG_SELECTORS = [
  ".ytp-caption-segment",
  ".ytp-caption-window-container",
  "[data-testid*='caption' i]",
  "[data-testid*='subtitle' i]",
  "[data-testid*='transcript' i]",
  "[class*='caption' i]",
  "[class*='subtitle' i]",
  "[class*='transcript' i]",
  "[id*='caption' i]",
  "[id*='subtitle' i]",
  "[id*='transcript' i]",
];

const WEAK_SELECTORS = [
  "[aria-live]",
  "[role='log']",
  "[role='status']",
  "[role='alert']",
];

const BANNED_PATTERN = /\bsubtitulado\s+instant\S{0,1}neo\b/i;
const BANNED_LINE_PATTERNS = [
  /^subt[ií]tulos?$/i,
  /^captions?$/i,
  /^transcript(?:ion)?$/i,
  /arrastra\s+hacia\s+arriba\s+para\s+b[uú]squedas\s+m[aá]s\s+precisas/i,
  /click\s+to\s+pause/i,
  /click\s+to\s+play/i,
];

const recentlySent = new Map();

function normalizeLine(line) {
  return line
    .toLowerCase()
    .replace(/[^\w\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function isVisible(element) {
  if (!element || !(element instanceof Element)) {
    return false;
  }
  const style = window.getComputedStyle(element);
  if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
    return false;
  }
  const rect = element.getBoundingClientRect();
  return rect.width > 2 && rect.height > 2;
}

function splitUsefulLines(text) {
  if (!text) {
    return [];
  }
  return text
    .split(/\n+/)
    .map((line) => line.replace(/\s+/g, " ").trim())
    .map((line) => line.replace(BANNED_PATTERN, " ").replace(/\s+/g, " ").trim())
    .filter((line) => line.length >= MIN_LINE_LENGTH && line.length <= MAX_LINE_LENGTH)
    .filter((line) => line.split(/\s+/).length >= 2)
    .filter((line) => !BANNED_LINE_PATTERNS.some((pattern) => pattern.test(line)))
    .filter((line) => /[A-Za-z]/.test(line));
}

function cleanupRecent(now) {
  for (const [key, ts] of recentlySent.entries()) {
    if (now - ts > DEDUPE_WINDOW_MS) {
      recentlySent.delete(key);
    }
  }
}

function shouldEmit(line, now) {
  const normalized = normalizeLine(line);
  if (!normalized) {
    return false;
  }
  if (BANNED_PATTERN.test(normalized)) {
    return false;
  }
  const previousTs = recentlySent.get(normalized);
  if (previousTs !== undefined && now - previousTs < REPEAT_GUARD_MS) {
    return false;
  }
  recentlySent.set(normalized, now);
  return true;
}

function collectCandidates() {
  const strongNodes = document.querySelectorAll(STRONG_SELECTORS.join(","));
  const lines = [];

  for (const node of strongNodes) {
    if (!isVisible(node)) {
      continue;
    }
    const text = node.innerText || node.textContent || "";
    const split = splitUsefulLines(text);
    if (split.length > 0) {
      lines.push(...split);
    }
  }

  if (lines.length > 0) {
    return lines;
  }

  // Fallback for pages without explicit caption/subtitle classes.
  const weakNodes = document.querySelectorAll(WEAK_SELECTORS.join(","));
  for (const node of weakNodes) {
    if (!isVisible(node) || !hasCaptionHint(node)) {
      continue;
    }
    const text = node.innerText || node.textContent || "";
    const split = splitUsefulLines(text);
    if (split.length > 0) {
      lines.push(...split);
    }
  }

  return lines;
}

function hasCaptionHint(element) {
  let current = element;
  for (let hop = 0; current && hop < 4; hop += 1) {
    const blob = [
      current.id || "",
      current.className || "",
      current.getAttribute?.("aria-label") || "",
      current.getAttribute?.("data-testid") || "",
      current.getAttribute?.("role") || "",
    ]
      .join(" ")
      .toLowerCase();

    if (
      blob.includes("caption") ||
      blob.includes("subtitle") ||
      blob.includes("transcript") ||
      blob.includes("subtitulo") ||
      blob.includes("subtitulado")
    ) {
      return true;
    }
    current = current.parentElement;
  }
  return false;
}

function emitLine(line) {
  chrome.runtime.sendMessage({
    type: "LIVE_TEXT",
    text: line,
    ts: Date.now() / 1000,
    page_url: window.location.href,
    page_title: document.title,
  });
}

function scanAndSend() {
  try {
    const now = Date.now();
    cleanupRecent(now);
    const lines = collectCandidates();
    for (const line of lines) {
      if (!shouldEmit(line, now)) {
        continue;
      }
      emitLine(line);
    }
  } catch {
    // Best effort only; avoid breaking the host page.
  }
}

setInterval(scanAndSend, SCAN_INTERVAL_MS);
scanAndSend();
