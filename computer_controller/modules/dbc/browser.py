from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import logging
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed

from .backends import BrowserBackend, get_browser_backend
from .cdp import CdpBrowserClient, CdpPageConnection, CdpTarget
from .page_events import PageEventListener
from .config import ControllerSettings
from .errors import ControllerError
from .models import (
    BrowserState,
    DomSnapshotRequest,
    SessionEnsureRequest,
    SessionInfo,
    TabInfo,
    TargetDescriptor,
    WaitCondition,
)

logger = logging.getLogger(__name__)
INVALID_URL_MESSAGE = "Cannot navigate to invalid URL"
_POST_ACTION_TARGET_DISCOVERY_POLLS = 4
_POST_ACTION_TARGET_DISCOVERY_POLL_SEC = 0.05
_POST_ACTION_NAVIGATION_SETTLE_POLLS = 10
_POST_ACTION_NAVIGATION_SETTLE_POLL_SEC = 0.1
_TRANSIENT_NEW_TAB_URLS = {"", "about:blank", "chrome://newtab/", "edge://newtab/"}

TARGET_HELPER = r"""
(target) => {
  const scope = target.scope_selector ? document.querySelector(target.scope_selector) : document;
  if (!scope) return { matched: 0, reason: "scope_not_found" };
  const normalize = (value) => (value || "").replace(/\s+/g, " ").trim();
  const exact = !!target.exact;
  const visibleRequired = target.must_be_visible ?? (target.visibility === "visible");
  const safeAttrValue = (value) => {
    const normalized = normalize(value);
    return /^[A-Za-z0-9._:-]+$/.test(normalized) ? normalized : null;
  };
  const escapeCss = (value) =>
    (window.CSS && typeof window.CSS.escape === "function")
      ? window.CSS.escape(value)
      : String(value).replace(/["'\\#.:\\[\\]\\s]/g, "\\$&");
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.visibility !== "hidden" && style.display !== "none" && rect.width > 0 && rect.height > 0;
  };
  const textMatches = (candidate, expected) => {
    const actual = normalize(candidate.innerText || candidate.textContent || "");
    const wanted = normalize(expected);
    return exact ? actual === wanted : actual.includes(wanted);
  };
  const roleValue = (el) => (el.getAttribute("role") || el.tagName || "").toLowerCase();
  const queryByLabel = () => {
    const label = Array.from(scope.querySelectorAll("label")).find((el) => textMatches(el, target.value));
    if (!label) return [];
    if (label.htmlFor) {
      const control = document.getElementById(label.htmlFor);
      return control ? [control] : [];
    }
    const nested = label.querySelector("input,textarea,select,[contenteditable='true']");
    return nested ? [nested] : [];
  };
  const selectorHint = (el) => {
    if (el.id) return `#${escapeCss(el.id)}`;
    const testId = el.getAttribute("data-testid") || el.getAttribute("data-test") || el.getAttribute("test-id");
    const safeTestId = safeAttrValue(testId);
    if (safeTestId) return `[data-testid="${safeTestId}"]`;
    const name = el.getAttribute("name");
    const safeName = safeAttrValue(name);
    if (safeName) return `${el.tagName.toLowerCase()}[name="${safeName}"]`;
    const safeAriaLabel = safeAttrValue(el.getAttribute("aria-label"));
    if (safeAriaLabel) return `${el.tagName.toLowerCase()}[aria-label="${safeAriaLabel}"]`;
    const safePlaceholder = safeAttrValue(el.getAttribute("placeholder"));
    if (safePlaceholder) return `${el.tagName.toLowerCase()}[placeholder="${safePlaceholder}"]`;
    return el.tagName.toLowerCase();
  };
  const candidateTarget = (el) => {
    const hint = selectorHint(el);
    if (hint && hint !== el.tagName.toLowerCase()) {
      try {
        const matches = Array.from(scope.querySelectorAll(hint));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: hint };
      } catch {}
    }
    if (el.tagName.toLowerCase() === "a" && el.getAttribute("href")) {
      try {
        const hrefSel = `a[href=${JSON.stringify(el.getAttribute("href"))}]`;
        const matches = Array.from(scope.querySelectorAll(hrefSel));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: hrefSel };
      } catch {}
    }
    try {
      const buildCssPath = (element) => {
        const parts = [];
        let current = element;
        while (current && current.parentElement) {
          const tag = current.tagName.toLowerCase();
          if (current.id) { parts.unshift(`#${CSS.escape(current.id)}`); break; }
          const siblings = Array.from(current.parentElement.children).filter(s => s.tagName === current.tagName);
          const idx = siblings.indexOf(current) + 1;
          parts.unshift(siblings.length > 1 ? `${tag}:nth-of-type(${idx})` : tag);
          current = current.parentElement;
        }
        return parts.join(" > ");
      };
      const path = buildCssPath(el);
      if (path) {
        const matches = Array.from(scope.querySelectorAll(path));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: path };
      }
    } catch {}
    return null;
  };
  const candidateInfo = (el, index) => {
    const role = roleValue(el) || null;
    const text = normalize(el.getAttribute("aria-label") || el.innerText || el.textContent || "") || null;
    const hint = selectorHint(el);
    const candidate = {
      role,
      text,
      selector_hint: hint,
      target: candidateTarget(el),
    };
    return Object.fromEntries(Object.entries(candidate).filter(([, value]) => value != null));
  };
  let candidates = [];
  switch (target.strategy) {
    case "selector":
      candidates = Array.from(scope.querySelectorAll(target.value));
      break;
    case "text":
      candidates = Array.from(scope.querySelectorAll("*")).filter((el) => textMatches(el, target.value));
      break;
    case "role":
      candidates = Array.from(scope.querySelectorAll("[role],button,a,input,select,textarea")).filter((el) => {
        const desiredRole = (target.role || target.value || "").toLowerCase();
        const desiredName = normalize(target.name || "");
        const actualName = normalize(el.getAttribute("aria-label") || el.innerText || el.textContent || "");
        const roleMatches = roleValue(el) === desiredRole || roleValue(el).includes(desiredRole);
        const nameMatches = !desiredName || (exact ? actualName === desiredName : actualName.includes(desiredName));
        return roleMatches && nameMatches;
      });
      break;
    case "label":
      candidates = queryByLabel();
      break;
    case "placeholder":
      candidates = Array.from(scope.querySelectorAll("[placeholder]")).filter((el) => {
        const actual = normalize(el.getAttribute("placeholder"));
        const wanted = normalize(target.value);
        return exact ? actual === wanted : actual.includes(wanted);
      });
      break;
    case "test_id":
      candidates = Array.from(scope.querySelectorAll("[data-testid],[data-test],[test-id]")).filter((el) => {
        const actuals = [
          el.getAttribute("data-testid"),
          el.getAttribute("data-test"),
          el.getAttribute("test-id"),
        ].filter(Boolean).map(normalize);
        const wanted = normalize(target.value);
        return actuals.some((actual) => exact ? actual === wanted : actual.includes(wanted));
      });
      break;
  }
  if (visibleRequired) {
    candidates = candidates.filter((el) => isVisible(el));
  }
  const matched = candidates.length;
  if (matched === 0) return { matched: 0 };
  const selected = target.index != null ? candidates[target.index] : candidates[0];
  if (!selected) return { matched, reason: "index_out_of_range" };
  if (target.index == null && matched > 1) {
    const interactiveTags = new Set(["button","a","input","select","textarea","summary"]);
    const ranked = [...candidates].sort((a, b) => {
      const aScore = interactiveTags.has(a.tagName.toLowerCase()) ? 0 : a.getAttribute("role") ? 1 : 2;
      const bScore = interactiveTags.has(b.tagName.toLowerCase()) ? 0 : b.getAttribute("role") ? 1 : 2;
      return aScore - bScore;
    });
    const ambiguityCandidates = ranked.slice(0, 2).map((el, index) => candidateInfo(el, index));
    return ambiguityCandidates.length ? { matched, candidates: ambiguityCandidates } : { matched };
  }
  selected.scrollIntoView({ block: "center", inline: "center" });
  const rect = selected.getBoundingClientRect();
  return {
    matched,
    x: rect.left + (rect.width / 2),
    y: rect.top + (rect.height / 2),
    visible: isVisible(selected),
    enabled: !selected.disabled,
    selector_hint: selected.id ? `#${selected.id}` : selected.tagName.toLowerCase(),
    text: normalize(selected.innerText || selected.textContent || ""),
  };
}
"""

TYPE_HELPER = r"""
(payload) => {
  const target = payload.target;
  const scope = target.scope_selector ? document.querySelector(target.scope_selector) : document;
  if (!scope) return { matched: 0, reason: "scope_not_found" };
  const normalize = (value) => (value || "").replace(/\s+/g, " ").trim();
  const exact = !!target.exact;
  const visibleRequired = target.must_be_visible ?? (target.visibility === "visible");
  const safeAttrValue = (value) => {
    const normalized = normalize(value);
    return /^[A-Za-z0-9._:-]+$/.test(normalized) ? normalized : null;
  };
  const escapeCss = (value) =>
    (window.CSS && typeof window.CSS.escape === "function")
      ? window.CSS.escape(value)
      : String(value).replace(/["'\\#.:\\[\\]\\s]/g, "\\$&");
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.visibility !== "hidden" && style.display !== "none" && rect.width > 0 && rect.height > 0;
  };
  const textMatches = (candidate, expected) => {
    const actual = normalize(candidate.innerText || candidate.textContent || "");
    const wanted = normalize(expected);
    return exact ? actual === wanted : actual.includes(wanted);
  };
  const roleValue = (el) => (el.getAttribute("role") || el.tagName || "").toLowerCase();
  const selectorHint = (el) => {
    if (el.id) return `#${escapeCss(el.id)}`;
    const testId = el.getAttribute("data-testid") || el.getAttribute("data-test") || el.getAttribute("test-id");
    const safeTestId = safeAttrValue(testId);
    if (safeTestId) return `[data-testid="${safeTestId}"]`;
    const name = el.getAttribute("name");
    const safeName = safeAttrValue(name);
    if (safeName) return `${el.tagName.toLowerCase()}[name="${safeName}"]`;
    const safeAriaLabel = safeAttrValue(el.getAttribute("aria-label"));
    if (safeAriaLabel) return `${el.tagName.toLowerCase()}[aria-label="${safeAriaLabel}"]`;
    const safePlaceholder = safeAttrValue(el.getAttribute("placeholder"));
    if (safePlaceholder) return `${el.tagName.toLowerCase()}[placeholder="${safePlaceholder}"]`;
    return el.tagName.toLowerCase();
  };
  const candidateTarget = (el) => {
    const hint = selectorHint(el);
    if (hint && hint !== el.tagName.toLowerCase()) {
      try {
        const matches = Array.from(scope.querySelectorAll(hint));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: hint };
      } catch {}
    }
    if (el.tagName.toLowerCase() === "a" && el.getAttribute("href")) {
      try {
        const hrefSel = `a[href=${JSON.stringify(el.getAttribute("href"))}]`;
        const matches = Array.from(scope.querySelectorAll(hrefSel));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: hrefSel };
      } catch {}
    }
    try {
      const buildCssPath = (element) => {
        const parts = [];
        let current = element;
        while (current && current.parentElement) {
          const tag = current.tagName.toLowerCase();
          if (current.id) { parts.unshift(`#${CSS.escape(current.id)}`); break; }
          const siblings = Array.from(current.parentElement.children).filter(s => s.tagName === current.tagName);
          const idx = siblings.indexOf(current) + 1;
          parts.unshift(siblings.length > 1 ? `${tag}:nth-of-type(${idx})` : tag);
          current = current.parentElement;
        }
        return parts.join(" > ");
      };
      const path = buildCssPath(el);
      if (path) {
        const matches = Array.from(scope.querySelectorAll(path));
        if (matches.length === 1 && matches[0] === el) return { strategy: "selector", value: path };
      }
    } catch {}
    return null;
  };
  const candidateInfo = (el, index) => {
    const role = roleValue(el) || null;
    const text = normalize(el.getAttribute("aria-label") || el.innerText || el.textContent || "") || null;
    const hint = selectorHint(el);
    const candidate = {
      role,
      text,
      selector_hint: hint,
      target: candidateTarget(el),
    };
    return Object.fromEntries(Object.entries(candidate).filter(([, value]) => value != null));
  };
  let candidates = [];
  switch (target.strategy) {
    case "selector":
      candidates = Array.from(scope.querySelectorAll(target.value));
      break;
    case "text":
      candidates = Array.from(scope.querySelectorAll("*")).filter((el) => textMatches(el, target.value));
      break;
    case "label": {
      const label = Array.from(scope.querySelectorAll("label")).find((el) => textMatches(el, target.value));
      if (label) {
        if (label.htmlFor) {
          const control = document.getElementById(label.htmlFor);
          candidates = control ? [control] : [];
        } else {
          const nested = label.querySelector("input,textarea,select,[contenteditable='true']");
          candidates = nested ? [nested] : [];
        }
      }
      break;
    }
    case "placeholder":
      candidates = Array.from(scope.querySelectorAll("[placeholder]")).filter((el) => {
        const actual = normalize(el.getAttribute("placeholder"));
        const wanted = normalize(target.value);
        return exact ? actual === wanted : actual.includes(wanted);
      });
      break;
    case "test_id":
      candidates = Array.from(scope.querySelectorAll("[data-testid],[data-test],[test-id]")).filter((el) => {
        const actuals = [
          el.getAttribute("data-testid"),
          el.getAttribute("data-test"),
          el.getAttribute("test-id"),
        ].filter(Boolean).map(normalize);
        const wanted = normalize(target.value);
        return actuals.some((actual) => exact ? actual === wanted : actual.includes(wanted));
      });
      break;
  }
  if (visibleRequired) {
    candidates = candidates.filter((el) => isVisible(el));
  }
  const matched = candidates.length;
  if (matched === 0) return { matched: 0 };
  const selected = target.index != null ? candidates[target.index] : candidates[0];
  if (!selected) return { matched, reason: "index_out_of_range" };
  if (target.index == null && matched > 1) {
    const interactiveTags = new Set(["button","a","input","select","textarea","summary"]);
    const ranked = [...candidates].sort((a, b) => {
      const aScore = interactiveTags.has(a.tagName.toLowerCase()) ? 0 : a.getAttribute("role") ? 1 : 2;
      const bScore = interactiveTags.has(b.tagName.toLowerCase()) ? 0 : b.getAttribute("role") ? 1 : 2;
      return aScore - bScore;
    });
    const ambiguityCandidates = ranked.slice(0, 2).map((el, index) => candidateInfo(el, index));
    return ambiguityCandidates.length ? { matched, candidates: ambiguityCandidates } : { matched };
  }
  selected.scrollIntoView({ block: "center", inline: "center" });
  selected.focus();
  if (payload.clear_first) {
    if (selected.isContentEditable) {
      selected.innerText = "";
    } else if ("value" in selected) {
      selected.value = "";
    }
    selected.dispatchEvent(new Event("input", { bubbles: true }));
    selected.dispatchEvent(new Event("change", { bubbles: true }));
  }
  return { matched, visible: isVisible(selected), enabled: !selected.disabled };
}
"""

SCROLL_HELPER = r"""
(payload) => {
  const normalize = (value) => (value || "").replace(/\s+/g, " ").trim();
  const visibleRectArea = (rect) => Math.max(0, rect.width) * Math.max(0, rect.height);
  const isScrollable = (el, axis) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (axis === "y") {
      return /(auto|scroll|overlay)/.test(style.overflowY || "") && el.scrollHeight > el.clientHeight;
    }
    return /(auto|scroll|overlay)/.test(style.overflowX || "") && el.scrollWidth > el.clientWidth;
  };
  const selectorHint = (el) => {
    if (!el) return null;
    if (el.id) return `#${CSS.escape(el.id)}`;
    const testId = el.getAttribute("data-testid") || el.getAttribute("data-test") || el.getAttribute("test-id");
    if (testId && /^[A-Za-z0-9._:-]+$/.test(testId)) return `[data-testid="${testId}"]`;
    return el.tagName.toLowerCase();
  };
  const candidateFromPoint = () => {
    const anchor = document.elementFromPoint(window.innerWidth / 2, Math.max(0, Math.min(window.innerHeight - 1, window.innerHeight / 2)));
    let current = anchor;
    while (current) {
      if (isScrollable(current, payload.axis)) return current;
      current = current.parentElement;
    }
    return null;
  };
  const resolveContainer = () => {
    if (payload.target && payload.target.strategy === "selector") {
      const el = document.querySelector(payload.target.value);
      if (!el) return { kind: "missing" };
      return { kind: "element", element: el, selector_hint: selectorHint(el) };
    }
    const scrollingElement = document.scrollingElement || document.documentElement || document.body;
    return { kind: "document", element: scrollingElement, selector_hint: "document" };
  };
  const offsetOf = (resolved) => {
    if (resolved.kind === "document") {
      return payload.axis === "y" ? window.scrollY : window.scrollX;
    }
    if (!resolved.element) return 0;
    return payload.axis === "y" ? resolved.element.scrollTop : resolved.element.scrollLeft;
  };
  const maxOffsetOf = (resolved) => {
    if (!resolved.element) return 0;
    if (payload.axis === "y") {
      return Math.max(0, resolved.element.scrollHeight - resolved.element.clientHeight);
    }
    return Math.max(0, resolved.element.scrollWidth - resolved.element.clientWidth);
  };
  const scrollByDelta = async (resolved) => {
    const deltaX = payload.axis === "x" ? payload.delta_px : 0;
    const deltaY = payload.axis === "y" ? payload.delta_px : 0;
    if (resolved.kind === "document") {
      window.scrollBy({ left: deltaX, top: deltaY, behavior: "instant" });
    } else {
      resolved.element.scrollBy({ left: deltaX, top: deltaY, behavior: "instant" });
    }
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  };

  const resolved = resolveContainer();
  if (resolved.kind === "missing") return { status: "target_not_found" };
  const previousOffset = offsetOf(resolved);
  const maxOffset = maxOffsetOf(resolved);
  const canScroll = maxOffset > previousOffset || previousOffset > 0;
  if (!canScroll && resolved.kind !== "document") {
    return {
      status: "not_scrollable",
      scrolled: false,
      previous_offset: previousOffset,
      new_offset: previousOffset,
      target_kind: "element",
      target_selector: resolved.selector_hint,
      axis: payload.axis,
      delta_px: Math.abs(payload.delta_px),
    };
  }
  if (!canScroll && resolved.kind === "document" && maxOffset === 0) {
    return {
      status: "not_scrollable",
      scrolled: false,
      previous_offset: previousOffset,
      new_offset: previousOffset,
      target_kind: "document",
      target_selector: resolved.selector_hint,
      axis: payload.axis,
      delta_px: Math.abs(payload.delta_px),
    };
  }

  return scrollByDelta(resolved).then(() => {
    const newOffset = offsetOf(resolved);
    return {
      status: "ok",
      scrolled: newOffset !== previousOffset,
      previous_offset: previousOffset,
      new_offset: newOffset,
      target_kind: resolved.kind === "document" ? "document" : "container",
      target_selector: resolved.selector_hint,
      axis: payload.axis,
      delta_px: Math.abs(payload.delta_px),
      movement_verified: newOffset !== previousOffset,
    };
  });
}
"""

DOM_SNAPSHOT_HELPER = r"""
(payload) => {
  const root = document.querySelector(payload.scope_selector);
  if (!root) return { nodes: [], truncated: false };
  const normalize = (value) => (value || "").replace(/\s+/g, " ").trim();
  const safeAttrValue = (value) => {
    const normalized = normalize(value);
    return /^[A-Za-z0-9._:-]+$/.test(normalized) ? normalized : null;
  };
  const escapeCss = (value) =>
    (window.CSS && typeof window.CSS.escape === "function")
      ? window.CSS.escape(value)
      : String(value).replace(/["'\\#.:\\[\\]\\s]/g, "\\$&");
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style.visibility !== "hidden" && style.display !== "none" && rect.width > 0 && rect.height > 0;
  };
  const isInteractable = (el) =>
    ["A", "BUTTON", "INPUT", "SELECT", "TEXTAREA"].includes(el.tagName) ||
    el.hasAttribute("role") ||
    el.tabIndex >= 0;
  const isUniqueWithinRoot = (selector, el) => {
    try {
      const matches = Array.from(root.querySelectorAll(selector));
      return matches.length === 1 && matches[0] === el;
    } catch {
      return false;
    }
  };
  const buildCssPath = (element) => {
    const parts = [];
    let current = element;
    while (current && current !== root && current.parentElement) {
      if (current.id) {
        parts.unshift(`#${escapeCss(current.id)}`);
        break;
      }
      const tag = current.tagName.toLowerCase();
      const siblings = Array.from(current.parentElement.children).filter((sibling) => sibling.tagName === current.tagName);
      const index = siblings.indexOf(current) + 1;
      parts.unshift(siblings.length > 1 ? `${tag}:nth-of-type(${index})` : tag);
      current = current.parentElement;
    }
    return parts.join(" > ");
  };
  const selectorHint = (el) => {
    if (el.id) {
      const selector = `#${escapeCss(el.id)}`;
      if (isUniqueWithinRoot(selector, el)) return selector;
    }
    const testAttrName = el.hasAttribute("data-testid")
      ? "data-testid"
      : el.hasAttribute("data-test")
        ? "data-test"
        : el.hasAttribute("test-id")
          ? "test-id"
          : null;
    if (testAttrName) {
      const safeTestId = safeAttrValue(el.getAttribute(testAttrName));
      if (safeTestId) {
        const selector = `[${testAttrName}="${safeTestId}"]`;
        if (isUniqueWithinRoot(selector, el)) return selector;
      }
    }
    const safeName = safeAttrValue(el.getAttribute("name"));
    if (safeName) {
      const selector = `${el.tagName.toLowerCase()}[name="${safeName}"]`;
      if (isUniqueWithinRoot(selector, el)) return selector;
    }
    const safeAriaLabel = safeAttrValue(el.getAttribute("aria-label"));
    if (safeAriaLabel) {
      const selector = `${el.tagName.toLowerCase()}[aria-label="${safeAriaLabel}"]`;
      if (isUniqueWithinRoot(selector, el)) return selector;
    }
    const safePlaceholder = safeAttrValue(el.getAttribute("placeholder"));
    if (safePlaceholder) {
      const selector = `${el.tagName.toLowerCase()}[placeholder="${safePlaceholder}"]`;
      if (isUniqueWithinRoot(selector, el)) return selector;
    }
    if (el.tagName === "A" && el.getAttribute("href")) {
      try {
        const selector = `a[href=${JSON.stringify(el.getAttribute("href"))}]`;
        if (isUniqueWithinRoot(selector, el)) return selector;
      } catch {}
    }
    const path = buildCssPath(el);
    if (path && (path.includes(">") || path.includes(":nth-of-type(") || path.startsWith("#")) && isUniqueWithinRoot(path, el)) {
      return path;
    }
    return null;
  };
  // Returns the ARIA role or the implied semantic role for native elements.
  // Native elements (input, button, a, etc.) have no explicit ARIA role but carry
  // a well-defined implied role that the LLM needs to target them correctly.
  const impliedRole = (el) => {
    const aria = el.getAttribute("role");
    if (aria) return aria;
    const tag = el.tagName;
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "INPUT") {
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "search") return "searchbox";
      if (type === "button" || type === "submit" || type === "reset") return "button";
      return "textbox";
    }
    if (tag === "BUTTON") return "button";
    if (tag === "A") return "link";
    if (tag === "SELECT") return "combobox";
    if (tag === "TEXTAREA") return "textbox";
    return null;
  };
  const isRejectedSubtreeRoot = (el) =>
    el.getAttribute("aria-hidden") === "true" ||
    el.hidden ||
    el.hasAttribute("inert");
  const isPresentationalWrapper = (el) => {
    const role = el.getAttribute("role");
    return role === "presentation" || role === "none";
  };
  const semanticTextTags = new Set([
    "H1", "H2", "H3", "H4", "H5", "H6",
    "LABEL", "LEGEND", "SUMMARY",
    "P", "TH", "TD", "DT", "DD",
    "CAPTION", "FIGCAPTION",
  ]);
  const mainRegionSelector = "main, [role='main'], article";
  const chromeRegionSelector = "header, nav, footer, aside, [role='banner'], [role='navigation'], [role='contentinfo'], [role='complementary']";
  const regionRank = (el) => {
    if (el.closest(mainRegionSelector)) return 0;
    if (el.closest(chromeRegionSelector)) return 2;
    return 1;
  };
  const directText = (el) => normalize(
    Array.from(el.childNodes)
      .filter((node) => node.nodeType === Node.TEXT_NODE)
      .map((node) => node.textContent || "")
      .join(" ")
  );
  const meaningfulText = (el, interactable) => {
    if (!payload.include_visible_text) return "";
    const labelled = normalize(el.getAttribute("aria-label"));
    const fullText = normalize(el.innerText || el.textContent || "");
    if (!fullText && !labelled) return "";
    if (interactable) return labelled || fullText;
    if (semanticTextTags.has(el.tagName) || el.childElementCount === 0) return fullText;
    return directText(el);
  };
  const isPriorityTextNode = (el, text) => {
    if (!text) return false;
    return semanticTextTags.has(el.tagName) || el.childElementCount === 0;
  };
  const compareCandidates = (left, right) => {
    if (left.region !== right.region) return left.region - right.region;
    return left.order - right.order;
  };
  const roundPx = (value) => Math.round(value * 100) / 100;
  const layoutRect = (el) => {
    const rect = el.getBoundingClientRect();
    return { x: roundPx(rect.x), y: roundPx(rect.y), width: roundPx(rect.width), height: roundPx(rect.height) };
  };
  const pushNode = (nodes, candidate) => {
    const node = {
      node_id: `n${nodes.length + 1}`,
      role: candidate.role,
      text: candidate.text || null,
      selector_hint: selectorHint(candidate.el),
      visible: candidate.visible,
      enabled: !candidate.el.disabled,
    };
    if (payload.include_layout) node.rect = layoutRect(candidate.el);
    nodes.push(node);
  };
  const prioritizedNodes = [];
  const visibleGenericNodes = [];
  const invisibleInteractables = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT, {
    acceptNode: (el) => {
      if (isRejectedSubtreeRoot(el)) return NodeFilter.FILTER_REJECT;
      if (isPresentationalWrapper(el)) return NodeFilter.FILTER_SKIP;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  let order = 0;
  while (walker.nextNode()) {
    const el = walker.currentNode;
    const visible = isVisible(el);
    const interactable = isInteractable(el);
    const text = meaningfulText(el, interactable);
    if (!visible && !(payload.include_interactables && interactable)) continue;
    if (!payload.include_interactables && !text) continue;
    if (!text && !(payload.include_interactables && interactable)) continue;
    const candidate = {
      el,
      order: order++,
      region: regionRank(el),
      role: impliedRole(el),
      text,
      visible,
    };
    if (!visible) {
      invisibleInteractables.push(candidate);
      continue;
    }
    if (interactable || isPriorityTextNode(el, text)) {
      prioritizedNodes.push(candidate);
      continue;
    }
    visibleGenericNodes.push(candidate);
  }
  prioritizedNodes.sort(compareCandidates);
  visibleGenericNodes.sort(compareCandidates);
  invisibleInteractables.sort(compareCandidates);
  const nodes = [];
  outer:
  for (const bucket of [prioritizedNodes, visibleGenericNodes, invisibleInteractables]) {
    for (const candidate of bucket) {
      if (nodes.length >= payload.max_nodes) break outer;
      pushNode(nodes, candidate);
    }
  }
  const totalCandidates = prioritizedNodes.length + visibleGenericNodes.length + invisibleInteractables.length;
  const result = { nodes, truncated: totalCandidates > payload.max_nodes };
  if (payload.include_layout) {
    result.viewport = {
      width: document.documentElement.clientWidth,
      height: document.documentElement.clientHeight,
      scroll_x: roundPx(window.scrollX),
      scroll_y: roundPx(window.scrollY),
      device_pixel_ratio: window.devicePixelRatio,
    };
  }
  return result;
}
"""


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _activate_window_for_pid(pid: int) -> bool:
    user32 = ctypes.windll.user32
    windows: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        process_id = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        if process_id.value == pid:
            windows.append(hwnd)
        return True

    user32.EnumWindows(enum_proc, 0)
    if not windows:
        return False
    hwnd = windows[0]
    user32.ShowWindow(hwnd, 5)
    return bool(user32.SetForegroundWindow(hwnd))


def default_timeout_for_condition(kind: str) -> int:
    mapping = {
        "url_is": 5000,
        "url_contains": 5000,
        "title_is": 5000,
        "title_contains": 5000,
        "element_visible": 5000,
        "element_hidden": 5000,
        "text_present": 5000,
        "text_absent": 5000,
        "dom_stable": 10000,
    }
    return mapping[kind]


def _sanitize_ambiguity_details(result: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = {"match_count": result["matched"]}
    raw_candidates = result.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        return details

    target_counts: dict[tuple[str, str], int] = {}
    for raw_candidate in raw_candidates[:2]:
        if not isinstance(raw_candidate, dict):
            continue
        raw_target = raw_candidate.get("target")
        if isinstance(raw_target, dict):
            strategy = raw_target.get("strategy")
            value = raw_target.get("value")
            if isinstance(strategy, str) and isinstance(value, str):
                key = (strategy, value)
                target_counts[key] = target_counts.get(key, 0) + 1

    candidates: list[dict[str, Any]] = []
    for raw_candidate in raw_candidates[:2]:
        if not isinstance(raw_candidate, dict):
            continue
        candidate: dict[str, Any] = {}
        for field_name in ("role", "text", "selector_hint"):
            value = raw_candidate.get(field_name)
            if isinstance(value, str) and value:
                candidate[field_name] = value
        raw_target = raw_candidate.get("target")
        if isinstance(raw_target, dict):
            strategy = raw_target.get("strategy")
            value = raw_target.get("value")
            if (
                isinstance(strategy, str)
                and isinstance(value, str)
                and target_counts.get((strategy, value), 0) == 1
            ):
                candidate["target"] = {"strategy": strategy, "value": value}
        if candidate:
            candidates.append(candidate)
    if candidates:
        details["candidates"] = candidates
    return details


def _is_invalid_url_navigation_error(exc: RuntimeError) -> bool:
    if exc.args and isinstance(exc.args[0], dict):
        message = exc.args[0].get("message")
        return isinstance(message, str) and INVALID_URL_MESSAGE in message
    return INVALID_URL_MESSAGE in str(exc)


@dataclass(slots=True)
class BrowserSession:
    settings: ControllerSettings
    session_id: str
    session_label: str | None
    browser_type: str
    backend: BrowserBackend
    process: subprocess.Popen[str] | None
    debugging_port: int
    user_data_dir: Path | None
    created_at: datetime = field(default_factory=_now_utc)
    active_tab_id: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_launch_command: list[str] = field(default_factory=list)
    page_events: PageEventListener | None = None

    @property
    def client(self) -> CdpBrowserClient:
        return CdpBrowserClient(self.debugging_port)

    async def wait_until_ready(self) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser process exited unexpectedly.")
            try:
                targets = await self.client.list_targets()
                if targets:
                    self.active_tab_id = targets[0].id
                    return
            except Exception:
                await asyncio.sleep(0.25)
                continue
        raise ControllerError("BROWSER_NOT_AVAILABLE", "Timed out waiting for the browser debugging endpoint.")

    async def list_tabs(self) -> list[TabInfo]:
        targets = await self.client.list_targets()
        if not targets:
            raise ControllerError("BROWSER_NOT_AVAILABLE", "No browser tabs are available.")
        if self.active_tab_id is None or not any(target.id == self.active_tab_id for target in targets):
            self.active_tab_id = targets[0].id
        return [
            TabInfo(tab_id=target.id, title=target.title, url=target.url, active=(target.id == self.active_tab_id))
            for target in targets
        ]

    async def session_info(self) -> SessionInfo:
        tabs = await self.list_tabs()
        return SessionInfo(
            session_id=self.session_id,
            session_label=self.session_label,
            browser_type=self.browser_type,
            attached=True,
            active_tab_id=self.active_tab_id,
            created_at=self.created_at,
            tab_count=len(tabs),
        )

    async def activate(self) -> tuple[bool, str | None]:
        target_activated = False
        if self.active_tab_id:
            try:
                await self.client.activate_target(self.active_tab_id)
                target_activated = True
            except Exception:
                target_activated = False
        if self.process is None:
            return target_activated or self.active_tab_id is not None, self.active_tab_id
        window_activated = _activate_window_for_pid(self.process.pid)
        return target_activated or window_activated, self.active_tab_id

    async def switch_tab(self, tab_id: str) -> None:
        tabs = await self.list_tabs()
        if not any(tab.tab_id == tab_id for tab in tabs):
            raise ControllerError("INVALID_REQUEST", f"Unknown tab_id: {tab_id}")
        await self.client.activate_target(tab_id)
        self.active_tab_id = tab_id

    async def get_browser_state(self) -> BrowserState:
        tabs = await self.list_tabs()
        active = next((tab for tab in tabs if tab.active), tabs[0])
        self.active_tab_id = active.tab_id
        try:
            live_state = await self._evaluate("( ) => ({ url: location.href, title: document.title })")
        except ControllerError:
            live_state = None
        if isinstance(live_state, dict):
            return BrowserState(
                url=live_state.get("url") or active.url,
                title=live_state.get("title") or active.title,
                active_tab_id=active.tab_id,
            )
        return BrowserState(url=active.url, title=active.title, active_tab_id=active.tab_id)

    async def _active_websocket_url(self) -> str:
        tabs = await self.client.list_targets()
        if not tabs:
            raise ControllerError("BROWSER_NOT_AVAILABLE", "No browser tabs are available.")
        if self.active_tab_id is None or not any(tab.id == self.active_tab_id for tab in tabs):
            self.active_tab_id = tabs[0].id
        for tab in tabs:
            if tab.id == self.active_tab_id:
                return tab.websocket_url
        raise ControllerError("BROWSER_NOT_AVAILABLE", "Unable to resolve active browser tab.")

    async def _evaluate(self, expression: str, arg: Any | None = None) -> Any:
        argument = "" if arg is None else json.dumps(arg)
        for attempt in range(2):
            try:
                async with CdpPageConnection(await self._active_websocket_url()) as page:
                    await page.send("Page.enable")
                    await page.send("Runtime.enable")
                    result = await page.send(
                        "Runtime.evaluate",
                        {
                            "expression": f"({expression})({argument})",
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                    )
                    return result.get("result", {}).get("value")
            except ConnectionClosed:
                if attempt == 1:
                    raise ControllerError(
                        "BROWSER_NOT_AVAILABLE",
                        "Browser debugging connection closed during page evaluation.",
                    )
                await self._recover_active_tab_after_disconnect()
        raise ControllerError("BROWSER_NOT_AVAILABLE", "Unable to evaluate browser state.")

    async def navigate(self, url: str) -> None:
        for attempt in range(2):
            try:
                async with CdpPageConnection(await self._active_websocket_url()) as page:
                    await page.send("Page.enable")
                    try:
                        await page.send("Page.navigate", {"url": url})
                    except RuntimeError as exc:
                        if _is_invalid_url_navigation_error(exc):
                            raise ControllerError(
                                "INVALID_REQUEST",
                                INVALID_URL_MESSAGE,
                                {"url": url},
                            ) from exc
                        raise
                    except ConnectionClosed:
                        pass
                await asyncio.sleep(0.5)
                await self._recover_active_tab_after_disconnect()
                return
            except ConnectionClosed:
                if attempt == 1:
                    raise ControllerError(
                        "BROWSER_NOT_AVAILABLE",
                        "Browser debugging connection closed during navigation.",
                    )
                await self._recover_active_tab_after_disconnect()

    async def _target_ids(self) -> set[str]:
        return {target.id for target in await self.client.list_targets()}

    def _pick_new_target(self, targets: list[CdpTarget]) -> CdpTarget:
        settled = [target for target in targets if target.url not in _TRANSIENT_NEW_TAB_URLS]
        return settled[-1] if settled else targets[-1]

    async def _rebind_active_tab_after_action(self, previous_target_ids: set[str]) -> None:
        new_target = await self._poll_for_new_target(previous_target_ids)
        if new_target is None:
            await self._refresh_active_tab()
            return
        self.active_tab_id = new_target.id
        try:
            await self.client.activate_target(new_target.id)
        except Exception:
            pass
        await self._wait_for_target_navigation(new_target.id)

    async def _poll_for_new_target(self, previous_target_ids: set[str]) -> CdpTarget | None:
        for attempt in range(_POST_ACTION_TARGET_DISCOVERY_POLLS):
            targets = await self.client.list_targets()
            new_targets = [target for target in targets if target.id not in previous_target_ids]
            if new_targets:
                return self._pick_new_target(new_targets)
            if attempt + 1 < _POST_ACTION_TARGET_DISCOVERY_POLLS:
                await asyncio.sleep(_POST_ACTION_TARGET_DISCOVERY_POLL_SEC)
        return None

    async def _wait_for_target_navigation(self, target_id: str) -> None:
        for attempt in range(_POST_ACTION_NAVIGATION_SETTLE_POLLS):
            targets = await self.client.list_targets()
            target = next((candidate for candidate in targets if candidate.id == target_id), None)
            if target is None:
                return
            self.active_tab_id = target.id
            if target.url not in _TRANSIENT_NEW_TAB_URLS:
                return
            if attempt + 1 < _POST_ACTION_NAVIGATION_SETTLE_POLLS:
                await asyncio.sleep(_POST_ACTION_NAVIGATION_SETTLE_POLL_SEC)

    async def press_key(self, key: str, modifiers: list[str] | None = None) -> None:
        modifiers = modifiers or []
        modifier_mask = 0
        for modifier in modifiers:
            lower = modifier.lower()
            if lower == "alt":
                modifier_mask |= 1
            elif lower == "control":
                modifier_mask |= 2
            elif lower == "meta":
                modifier_mask |= 4
            elif lower == "shift":
                modifier_mask |= 8
        _KEY_CODES: dict[str, tuple[int, str]] = {
            "Enter": (13, "Enter"),
            "Tab": (9, "Tab"),
            "Escape": (27, "Escape"),
            "Backspace": (8, "Backspace"),
            "Delete": (46, "Delete"),
            "PageDown": (34, "PageDown"),
            "PageUp": (33, "PageUp"),
            "ArrowDown": (40, "ArrowDown"),
            "ArrowUp": (38, "ArrowUp"),
            "ArrowLeft": (37, "ArrowLeft"),
            "ArrowRight": (39, "ArrowRight"),
            "Home": (36, "Home"),
            "End": (35, "End"),
            " ": (32, "Space"),
            "Space": (32, "Space"),
        }
        vk, code = _KEY_CODES.get(key, (0, key))
        base_params = {
            "key": key if key != "Space" else " ",
            "code": code,
            "modifiers": modifier_mask,
        }
        if vk:
            base_params["windowsVirtualKeyCode"] = vk
            base_params["nativeVirtualKeyCode"] = vk
        # Keys that produce a character value fire keypress in real browsers.
        # Enter and Space are the primary submission keys; without keypress many
        # form handlers (React, Yahoo Finance, etc.) never see the submission event.
        _CHAR_TEXT: dict[str, str] = {"Enter": "\r", " ": " ", "Space": " "}
        char_text = _CHAR_TEXT.get(key if key != "Space" else " ")
        should_rebind = key in {"Enter", " ", "Space"}
        previous_target_ids = await self._target_ids() if should_rebind else set()
        try:
            async with CdpPageConnection(await self._active_websocket_url()) as page:
                await page.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **base_params})
                if char_text:
                    await page.send("Input.dispatchKeyEvent", {
                        "type": "char", "key": char_text,
                        "text": char_text, "unmodifiedText": char_text,
                    })
                await page.send("Input.dispatchKeyEvent", {"type": "keyUp", **base_params})
        except ConnectionClosed as exc:
            await self._recover_active_tab_after_disconnect()
            raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser debugging connection closed during key press.") from exc
        if should_rebind:
            await self._rebind_active_tab_after_action(previous_target_ids)

    async def scroll(
        self,
        *,
        target_strategy: str,
        target_value: str | None,
        direction: str,
        delta_px: int,
    ) -> dict[str, Any]:
        axis = "y" if direction in {"up", "down"} else "x"
        signed_delta = -delta_px if direction in {"up", "left"} else delta_px
        payload = {
            "target": {"strategy": target_strategy, "value": target_value},
            "axis": axis,
            "delta_px": signed_delta,
        }
        result = await self._evaluate(SCROLL_HELPER, payload)
        if result.get("status") == "target_not_found":
            raise ControllerError("TARGET_NOT_FOUND", "No matching scroll target was found.")
        return {
            "scrolled": bool(result.get("scrolled")),
            "axis": result.get("axis", axis),
            "delta_px": result.get("delta_px", abs(delta_px)),
            "previous_offset": result.get("previous_offset", 0),
            "new_offset": result.get("new_offset", 0),
            "target_kind": result.get("target_kind", "document"),
            "target_selector": result.get("target_selector"),
            "movement_verified": bool(result.get("movement_verified")),
        }

    async def _resolve_target(self, target: TargetDescriptor) -> dict[str, Any]:
        result = await self._evaluate(TARGET_HELPER, target.model_dump(exclude_none=True))
        if result["matched"] == 0:
            raise ControllerError("TARGET_NOT_FOUND", "No matching element was found.")
        if result["matched"] > 1:
            raise ControllerError(
                "TARGET_AMBIGUOUS",
                "More than one visible element matched target.",
                _sanitize_ambiguity_details(result),
            )
        if not result.get("enabled", True):
            raise ControllerError("TARGET_NOT_INTERACTABLE", "Target element is disabled.")
        return result

    async def click(self, target: TargetDescriptor) -> dict[str, Any]:
        resolved = await self._resolve_target(target)
        previous_target_ids = await self._target_ids()
        try:
            async with CdpPageConnection(await self._active_websocket_url()) as page:
                for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
                    params = {
                        "type": event_type,
                        "x": resolved["x"],
                        "y": resolved["y"],
                        "button": "left",
                    }
                    if event_type != "mouseMoved":
                        params["clickCount"] = 1
                    await page.send("Input.dispatchMouseEvent", params)
        except ConnectionClosed as exc:
            await self._recover_active_tab_after_disconnect()
            raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser debugging connection closed during click.") from exc
        await self._rebind_active_tab_after_action(previous_target_ids)
        return {"matched": 1, "clicked": True}

    async def type_text(self, target: TargetDescriptor, text: str, clear_first: bool, submit: bool) -> dict[str, Any]:
        payload = {"target": target.model_dump(exclude_none=True), "clear_first": clear_first}
        result = await self._evaluate(TYPE_HELPER, payload)
        if result["matched"] == 0:
            raise ControllerError("TARGET_NOT_FOUND", "No matching input element was found.")
        if result["matched"] > 1:
            raise ControllerError(
                "TARGET_AMBIGUOUS",
                "More than one visible element matched target.",
                _sanitize_ambiguity_details(result),
            )
        if not result.get("enabled", True):
            raise ControllerError("TARGET_NOT_INTERACTABLE", "Target element is disabled.")
        # Insert text and (if submit=True) dispatch Enter within the same CDP
        # connection so the element cannot lose focus between the two operations.
        _enter_params = {
            "key": "Enter", "code": "Enter", "modifiers": 0,
            "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
        }
        previous_target_ids = await self._target_ids() if submit else set()
        try:
            async with CdpPageConnection(await self._active_websocket_url()) as page:
                await page.send("Input.insertText", {"text": text})
                if submit:
                    await page.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **_enter_params})
                    await page.send("Input.dispatchKeyEvent", {"type": "char", "key": "\r", "text": "\r", "unmodifiedText": "\r"})
                    await page.send("Input.dispatchKeyEvent", {"type": "keyUp", **_enter_params})
        except ConnectionClosed as exc:
            await self._recover_active_tab_after_disconnect()
            raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser debugging connection closed during text entry.") from exc
        if submit:
            await self._rebind_active_tab_after_action(previous_target_ids)
        return {"matched": 1, "typed": True, "submitted": submit}

    async def wait_for(self, condition: WaitCondition) -> dict[str, Any]:
        timeout_ms = condition.timeout_ms or default_timeout_for_condition(condition.kind)
        deadline = time.monotonic() + (timeout_ms / 1000)
        if condition.kind == "dom_stable":
            return await self._wait_for_dom_stable(deadline)
        while time.monotonic() < deadline:
            if await self._check_condition(condition):
                return {"condition_met": True, "kind": condition.kind}
            await asyncio.sleep(0.25)
        if condition.kind in {"url_is", "url_contains"}:
            raise ControllerError("NAVIGATION_TIMEOUT", "Navigation wait timed out.")
        raise ControllerError("WAIT_TIMEOUT", "Wait condition timed out.")

    async def _check_condition(self, condition: WaitCondition) -> bool:
        state = await self.get_browser_state()
        if condition.kind == "url_is":
            return state.url == condition.value
        if condition.kind == "url_contains":
            return (condition.value or "") in (state.url or "")
        if condition.kind == "title_is":
            return state.title == condition.value
        if condition.kind == "title_contains":
            return (condition.value or "") in (state.title or "")
        if condition.kind == "element_visible":
            await self._resolve_target(condition.target or TargetDescriptor(strategy="selector", value="body"))
            return True
        if condition.kind == "element_hidden":
            try:
                await self._resolve_target(condition.target or TargetDescriptor(strategy="selector", value="body"))
                return False
            except ControllerError as exc:
                return exc.code == "TARGET_NOT_FOUND"
        if condition.kind == "text_present":
            return await self._text_present(condition.target, condition.value or "")
        if condition.kind == "text_absent":
            return not await self._text_present(condition.target, condition.value or "")
        return False

    async def _text_present(self, target: TargetDescriptor | None, value: str) -> bool:
        expression = r"""
        (payload) => {
          const root = payload.target
            ? (payload.target.scope_selector
                ? document.querySelector(payload.target.scope_selector)
                : (payload.target.strategy === "selector" ? document.querySelector(payload.target.value) : document.body))
            : document.body;
          if (!root) return false;
          const text = (root.innerText || root.textContent || "").replace(/\s+/g, " ").trim();
          return text.includes(payload.value);
        }
        """
        return bool(
            await self._evaluate(
                expression,
                {"target": target.model_dump(exclude_none=True) if target else None, "value": value},
            )
        )

    async def _wait_for_dom_stable(self, deadline: float) -> dict[str, Any]:
        last_signature = None
        stable_count = 0
        expression = "( ) => ({ url: location.href, title: document.title, count: document.getElementsByTagName('*').length, text: (document.body?.innerText || '').slice(0, 2000) })"
        while time.monotonic() < deadline:
            signature = await self._evaluate(expression)
            if signature == last_signature:
                stable_count += 1
            else:
                stable_count = 0
                last_signature = signature
            if stable_count >= 2:
                return {"condition_met": True, "kind": "dom_stable"}
            await asyncio.sleep(0.5)
        raise ControllerError("WAIT_TIMEOUT", "DOM stability wait timed out.")

    async def get_viewport_physical_offsets(self) -> dict[str, int]:
        expression = r"""
        () => {
            return {
                screenX: window.screenX,
                screenY: window.screenY,
                outerWidth: window.outerWidth,
                outerHeight: window.outerHeight,
                innerHeight: window.innerHeight,
                devicePixelRatio: window.devicePixelRatio,
            };
        }
        """
        geometry = await self._evaluate(expression)
        if not geometry:
            return {"x": 0, "y": 0}

        scale = geometry.get("devicePixelRatio", 1.0)
        screen_x = geometry.get("screenX", 0)
        screen_y = geometry.get("screenY", 0)
        outer_height = geometry.get("outerHeight", 0)
        inner_height = geometry.get("innerHeight", 0)

        page_reports_window_size = geometry.get("outerWidth", 0) > 0 and outer_height > 0
        if not page_reports_window_size:
            bounds = await self._window_bounds()
            if bounds is not None:
                screen_x = bounds["left"]
                screen_y = bounds["top"]
                outer_height = bounds["height"]

        chrome_height_physical = (outer_height - inner_height) * scale
        offset_x = screen_x * scale
        offset_y = (screen_y * scale) + chrome_height_physical

        return {"x": int(offset_x), "y": int(offset_y)}

    async def _window_bounds(self) -> dict[str, Any] | None:
        try:
            websocket_url = await self._active_websocket_url()
            async with CdpPageConnection(websocket_url) as page:
                window = await page.send("Browser.getWindowForTarget", {"targetId": self.active_tab_id})
        except (RuntimeError, ConnectionClosed, OSError) as exc:
            logger.warning("viewport offsets: page reports no window size and Browser.getWindowForTarget failed: %s", exc)
            return None
        return window.get("bounds")

    async def dom_snapshot(self, request: DomSnapshotRequest) -> dict[str, Any]:
        result, state, offsets = await asyncio.gather(
            self._evaluate(DOM_SNAPSHOT_HELPER, request.model_dump()),
            self.get_browser_state(),
            self.get_viewport_physical_offsets(),
        )
        nodes = result.get("nodes", []) if isinstance(result, dict) else result
        truncated = result.get("truncated", False) if isinstance(result, dict) else False
        viewport = result.get("viewport") if isinstance(result, dict) else None
        if truncated:
            logger.warning("dom_snapshot: node budget exhausted (url=%s, nodes=%d) — snapshot is incomplete", state.url, len(nodes))
        snapshot = {
            "snapshot_id": f"dom_{uuid.uuid4().hex[:8]}",
            "url": state.url or "",
            "title": state.title or "",
            "nodes": nodes,
            "truncated": truncated,
            "viewport_physical_offset_x": offsets["x"],
            "viewport_physical_offset_y": offsets["y"],
        }
        if viewport is not None:
            snapshot["viewport"] = viewport
        return snapshot

    async def screenshot(self, artifact_dir: Path, full_page: bool) -> dict[str, str]:
        screenshot_id = f"shot_{uuid.uuid4().hex[:8]}"
        output_path = artifact_dir / f"{screenshot_id}.png"
        try:
            async with CdpPageConnection(await self._active_websocket_url()) as page:
                await page.send("Page.enable")
                if full_page:
                    layout = await page.send("Page.getLayoutMetrics")
                    content_size = layout["contentSize"]
                    await page.send(
                        "Emulation.setDeviceMetricsOverride",
                        {
                            "width": int(content_size["width"]),
                            "height": int(content_size["height"]),
                            "deviceScaleFactor": 1,
                            "mobile": False,
                        },
                    )
                result = await page.send("Page.captureScreenshot", {"format": "png"})
        except ConnectionClosed as exc:
            await self._recover_active_tab_after_disconnect()
            raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser debugging connection closed during screenshot capture.") from exc
        output_path.write_bytes(base64.b64decode(result["data"]))
        return {"screenshot_id": screenshot_id, "path": str(output_path)}

    async def _refresh_active_tab(self) -> None:
        tabs = await self.client.list_targets()
        if not tabs:
            return
        if self.active_tab_id is None or not any(tab.id == self.active_tab_id for tab in tabs):
            self.active_tab_id = tabs[0].id

    async def _recover_active_tab_after_disconnect(self) -> None:
        await asyncio.sleep(0.5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                await self._refresh_active_tab()
                tabs = await self.client.list_targets()
                if tabs:
                    if self.active_tab_id is None or not any(tab.id == self.active_tab_id for tab in tabs):
                        self.active_tab_id = tabs[0].id
                    return
            except Exception:
                await asyncio.sleep(0.25)
        raise ControllerError(
            "BROWSER_NOT_AVAILABLE",
            "Unable to recover the active browser tab after a debugging disconnect.",
            {"launch_command": self.last_launch_command},
        )

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.backend.terminate_process_tree(self.process.pid)


class BrowserSessionManager:
    def __init__(self, settings: ControllerSettings) -> None:
        self._settings = settings
        # Runtime-only execution handles. These are not durable workflow sessions
        # and are intentionally not persisted outside the current DBC process.
        self._sessions: dict[str, BrowserSession] = {}
        self._lock = asyncio.Lock()

    async def ensure_session(self, request: SessionEnsureRequest) -> BrowserSession:
        if request.headless:
            raise ControllerError("INVALID_REQUEST", "Only headless=false is supported.")
        async with self._lock:
            existing = self._resolve_existing_session(request)
            if existing is not None:
                if request.session_label is not None:
                    existing.session_label = request.session_label
                if request.tab_disposition == "new_tab":
                    await self._bind_fresh_tab(existing, initial_url=request.initial_url)
                return existing
            if request.attach_policy == "reuse_only":
                session = await asyncio.wait_for(self._attach_session(request), timeout=10)
                self._register(session)
                return session
            try:
                if request.attach_policy == "create_new":
                    session = await asyncio.wait_for(self._launch_and_attach_session(request, force_new=True), timeout=30)
                elif self._settings.attach_mode_default == "attach" and request.attach_policy == "reuse_or_create":
                    try:
                        session = await asyncio.wait_for(self._attach_session(request), timeout=10)
                    except (ControllerError, TimeoutError):
                        session = await asyncio.wait_for(self._launch_and_attach_session(request, force_new=False), timeout=30)
                else:
                    session = await asyncio.wait_for(self._create_session(request), timeout=20)
            except TimeoutError as exc:
                raise ControllerError(
                    "BROWSER_NOT_AVAILABLE",
                    "Timed out while creating or attaching to the browser session.",
                ) from exc
            self._register(session)
        return session

    def _register(self, session: BrowserSession) -> None:
        self._sessions[session.session_id] = session
        if session.page_events is None:
            session.page_events = PageEventListener(
                active_tab_id=lambda: session.active_tab_id,
                websocket_url_for_tab=session.client.websocket_url_for_target,
            )
        session.page_events.start()

    def _resolve_existing_session(self, request: SessionEnsureRequest) -> BrowserSession | None:
        if request.session_id and request.session_id in self._sessions:
            return self._sessions[request.session_id]
        if request.session_id:
            return None
        if request.attach_policy in {"reuse_or_create", "reuse_only"}:
            for session in self._sessions.values():
                if session.browser_type == request.browser_type:
                    return session
        return None

    async def _create_session(self, request: SessionEnsureRequest) -> BrowserSession:
        session_id = request.session_id or f"sess_{uuid.uuid4().hex[:8]}"
        debugging_port = _find_free_port()
        user_data_dir = self._settings.user_data_root / session_id
        user_data_dir.mkdir(parents=True, exist_ok=True)
        backend = get_browser_backend(request.browser_type)
        executable = self._settings.browser_executable if request.browser_type == self._settings.default_browser_backend else backend.detect_executable()
        bootstrap_url = "about:blank" if request.tab_disposition == "new_tab" else (request.initial_url or "about:blank")
        command = backend.build_isolated_launch_command(
            executable=executable,
            debugging_port=debugging_port,
            user_data_dir=user_data_dir,
            initial_url=bootstrap_url,
        )
        logger.info("Launching isolated %s browser session on port %s", backend.name, debugging_port)
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        session = BrowserSession(
            settings=self._settings,
            session_id=session_id,
            session_label=request.session_label,
            browser_type=request.browser_type,
            backend=backend,
            process=process,
            debugging_port=debugging_port,
            user_data_dir=user_data_dir,
            last_launch_command=command,
        )
        await session.wait_until_ready()
        if request.tab_disposition == "new_tab":
            await self._bind_fresh_tab(session, initial_url=request.initial_url)
        return session

    async def _launch_and_attach_session(self, request: SessionEnsureRequest, *, force_new: bool) -> BrowserSession:
        backend = get_browser_backend(request.browser_type)
        executable = self._settings.browser_executable if request.browser_type == self._settings.default_browser_backend else backend.detect_executable()
        process, command = self._launch_attachable_browser(
            backend=backend,
            executable=executable,
            initial_url="about:blank" if request.tab_disposition == "new_tab" else (request.initial_url or "about:blank"),
            force_new=force_new,
        )
        session = await self._attach_session(request, process=process)
        session.last_launch_command = command
        return session

    def _launch_attachable_browser(
        self,
        *,
        backend: BrowserBackend,
        executable: str,
        initial_url: str,
        force_new: bool,
    ) -> tuple[subprocess.Popen[str], list[str]]:
        if backend.name == "edge":
            logger.info("Launching attachable Edge instance on port %s (force_new=%s)", backend.default_debug_port, force_new)
            backend.kill_all_processes()
            command = backend.build_attach_launch_command(
                executable=executable,
                debugging_port=backend.default_debug_port,
                initial_url=initial_url,
            )
        else:
            logger.info("Launching attachable Chrome instance on port %s", backend.default_debug_port)
            command = backend.build_attach_launch_command(
                executable=executable,
                debugging_port=backend.default_debug_port,
                initial_url=initial_url,
                user_data_dir=self._settings.chrome_attach_profile_dir,
            )
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
        return process, command

    async def _attach_session(self, request: SessionEnsureRequest, process: subprocess.Popen[str] | None = None) -> BrowserSession:
        session_id = request.session_id or f"sess_{uuid.uuid4().hex[:8]}"
        backend = get_browser_backend(request.browser_type)
        session = BrowserSession(
            settings=self._settings,
            session_id=session_id,
            session_label=request.session_label,
            browser_type=request.browser_type,
            backend=backend,
            process=process,
            debugging_port=backend.default_debug_port,
            user_data_dir=None,
            last_launch_command=[f"attach://127.0.0.1:{backend.default_debug_port}"] if process is None else [],
        )
        logger.info("Attaching DBC session %s to %s on port %s", session_id, backend.name, backend.default_debug_port)
        await session.wait_until_ready()
        if request.tab_disposition == "new_tab":
            await self._bind_fresh_tab(session, initial_url=request.initial_url)
        elif request.initial_url:
            await session.navigate(request.initial_url)
        return session

    async def _bind_fresh_tab(self, session: BrowserSession, *, initial_url: str | None) -> None:
        new_target = await session.client.create_target(initial_url or "about:blank")
        session.active_tab_id = new_target.id
        await session.client.activate_target(new_target.id)
        await session._refresh_active_tab()

    def get_session(self, session_id: str) -> BrowserSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise ControllerError("SESSION_NOT_FOUND", "Requested session was not found.")
        return session

    async def shutdown(self) -> None:
        for session in list(self._sessions.values()):
            if session.page_events is not None:
                await session.page_events.stop()
            session.close()
