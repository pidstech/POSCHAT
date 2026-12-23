/* SPDX-FileCopyrightText: 2026 Beomjoon Kim
   SPDX-License-Identifier: AGPL-3.0-only */
/* 2.9.9: PDF.js 6은 최신 브라우저 기능(Promise.try·Promise.withResolvers·URL.parse·Math.sumPrecise·AbortSignal.any 등)을 그대로 쓴다.
   조금 오래된 웹뷰(macOS의 Safari 18.2 전, 업데이트가 멈춘 WebView2)에서는 "Promise.try is not a function" 같은 오류로
   논문 화면이 멈췄다. 없는 것만 채운다(있으면 건드리지 않는다). 화면(index.html)과 PDF 작업자(pdf-worker.js) 양쪽에서 읽는다. */
(function (g) {
  if (typeof Promise.withResolvers !== "function") {
    Promise.withResolvers = function () {
      let resolve, reject;
      const promise = new this((a, b) => { resolve = a; reject = b; });
      return { promise, resolve, reject };
    };
  }
  if (typeof Promise.try !== "function") {
    Promise.try = function (fn, ...args) { return new this((resolve) => resolve(fn(...args))); };
  }
  if (typeof Math.sumPrecise !== "function") {
    Math.sumPrecise = function (items) {   // Neumaier 합(정밀도는 거의 같다)
      let sum = 0, c = 0, any = false;
      for (const x of items) {
        if (typeof x !== "number") throw new TypeError("Math.sumPrecise: 숫자가 아닙니다");
        any = true;
        const t = sum + x;
        c += Math.abs(sum) >= Math.abs(x) ? (sum - t) + x : (x - t) + sum;
        sum = t;
      }
      return any ? sum + c : -0;
    };
  }
  if (g.URL && typeof g.URL.parse !== "function") {
    g.URL.parse = function (url, base) { try { return base === undefined ? new g.URL(url) : new g.URL(url, base); } catch (e) { return null; } };
  }
  if (g.URL && typeof g.URL.canParse !== "function") {
    g.URL.canParse = function (url, base) { return g.URL.parse(url, base) !== null; };
  }
  if (g.AbortSignal && typeof g.AbortSignal.any !== "function") {
    g.AbortSignal.any = function (signals) {
      const ctl = new AbortController();
      for (const s of signals) {
        if (s.aborted) { ctl.abort(s.reason); break; }
        s.addEventListener("abort", () => ctl.abort(s.reason), { once: true });
      }
      return ctl.signal;
    };
  }
  const def = (obj, name, fn) => { if (obj && typeof obj[name] !== "function") Object.defineProperty(obj, name, { value: fn, writable: true, configurable: true }); };
  def(Array.prototype, "at", function (i) { i = Math.trunc(i) || 0; if (i < 0) i += this.length; return this[i]; });
  def(Array.prototype, "findLast", function (fn, self) { for (let i = this.length - 1; i >= 0; i--) if (fn.call(self, this[i], i, this)) return this[i]; return undefined; });
  def(Array.prototype, "with", function (i, v) { const a = Array.from(this); a[i < 0 ? a.length + i : i] = v; return a; });
  def(Object, "hasOwn", function (o, k) { return Object.prototype.hasOwnProperty.call(o, k); });
  def(Set.prototype, "intersection", function (other) { const out = new Set(); for (const x of this) if (other.has(x)) out.add(x); return out; });
  def(Set.prototype, "difference", function (other) { const out = new Set(); for (const x of this) if (!other.has(x)) out.add(x); return out; });
})(typeof globalThis !== "undefined" ? globalThis : self);
