/* Original, offline vector console portraits. Hardware is drawn from its form alone:
   no logos or wordmarks. Detection never guesses from a port.

   Every portrait is one self-contained 16:9 SVG on the launcher's plain charcoal card,
   so hardware alone supplies the character and app tiles keep equal weight. Baking the whole
   scene into one image keeps focus from repainting gradients on older TVs.
   Heroes are drawn around x=0 with the floor at y=0; up is negative. */
(function (root) {
  'use strict';
  var defs, seen, uid;
  function reset() { defs = ''; seen = {}; uid = 0; }
  function stops(list) {
    return list.map(function (s, i) {
      var plain = typeof s === 'string', offset = plain ? (list.length > 1 ? i / (list.length - 1) : 0) : s[0];
      var opacity = plain || s[2] === undefined ? '' : ' stop-opacity="' + s[2] + '"';
      return '<stop offset="' + Math.round(offset * 1000) / 1000 + '" stop-color="' + (plain ? s : s[1]) + '"' + opacity + '/>';
    }).join('');
  }
  function define(tag, attrs, list) {
    var key = tag + attrs + JSON.stringify(list);
    if (!seen[key]) { seen[key] = 'g' + (uid++); defs += '<' + tag + ' id="' + seen[key] + '" ' + attrs + '>' + stops(list) + '</' + tag + '>'; }
    return 'url(#' + seen[key] + ')';
  }
  function args(a) { return Array.prototype.slice.call(a); }
  function V() { return define('linearGradient', 'x1="0" y1="0" x2="0" y2="1"', args(arguments)); }
  function H() { return define('linearGradient', 'x1="0" y1="0" x2="1" y2="0"', args(arguments)); }
  function D() { return define('linearGradient', 'x1="0" y1="0" x2="1" y2="1"', args(arguments)); }
  function G(list, cx, cy, r) { return define('radialGradient', 'cx="' + (cx === undefined ? .5 : cx) + '" cy="' + (cy === undefined ? .5 : cy) + '" r="' + (r || .5) + '"', list); }
  function x(extra) { return extra ? ' ' + extra : ''; }
  function p(d, fill, extra) { return '<path d="' + d + '" fill="' + fill + '"' + x(extra) + '/>'; }
  function r(px, py, w, h, rad, fill, extra) { return '<rect x="' + px + '" y="' + py + '" width="' + w + '" height="' + h + '"' + (rad ? ' rx="' + rad + '"' : '') + ' fill="' + fill + '"' + x(extra) + '/>'; }
  function c(cx, cy, rad, fill, extra) { return '<circle cx="' + cx + '" cy="' + cy + '" r="' + rad + '" fill="' + fill + '"' + x(extra) + '/>'; }
  function e(cx, cy, rx, ry, fill, extra) { return '<ellipse cx="' + cx + '" cy="' + cy + '" rx="' + rx + '" ry="' + ry + '" fill="' + fill + '"' + x(extra) + '/>'; }
  function s(d, color, width, extra) { return '<path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="' + width + '" stroke-linecap="round" stroke-linejoin="round"' + x(extra) + '/>'; }
  function g(attrs, content) { return '<g ' + attrs + '>' + content + '</g>'; }
  function ring(cx, cy, rad, color, width, opacity) { return '<circle cx="' + cx + '" cy="' + cy + '" r="' + rad + '" fill="none" stroke="' + color + '" stroke-width="' + width + '" opacity="' + opacity + '"/>'; }
  function times(n, fn) { var out = ''; for (var i = 0; i < n; i++) { out += fn(i); } return out; }

  /* Shared hardware vocabulary: large enough to survive couch distance. */
  function slab(w, h, depth, inset, top, front, radius) {
    var a = -w / 2, b = w / 2, y = -h, t = y - depth, k = 10;
    return p('M' + a + ' ' + y + 'L' + (a + inset - 2) + ' ' + (t + k) + 'Q' + (a + inset) + ' ' + t + ' ' + (a + inset + k) + ' ' + t + 'H' + (b - inset - k) + 'Q' + (b - inset) + ' ' + t + ' ' + (b - inset + 2) + ' ' + (t + k) + 'L' + b + ' ' + y + 'Z', top) +
      r(a, y, w, h, radius === undefined ? 5 : radius, front) +
      s('M' + (a + 5) + ' ' + y + 'H' + (b - 5), '#fff', 1.6, 'opacity=".34"');
  }
  function feet(w, color) { return r(-w / 2 + 26, -3, 34, 5, 2, color || '#050505') + r(w / 2 - 60, -3, 34, 5, 2, color || '#050505'); }
  function port(px, py, w, h, rim, body) { return r(px - 1.5, py - 1.5, w + 3, h + 3, 5, rim || '#ffffff2e') + r(px, py, w, h, 4, body || V('#050608', '#1a1c21')); }
  function stick(cx, cy, rad, base, cap) { return c(cx, cy, rad, base || '#0b0c10') + c(cx, cy, rad * .72, cap || G([[0, '#565a66'], [1, '#1b1d24']], .4, .3, .8)); }
  function diamond(cx, cy, gap, rad, fill) { return c(cx, cy - gap, rad, fill) + c(cx + gap, cy, rad, fill) + c(cx, cy + gap, rad, fill) + c(cx - gap, cy, rad, fill); }
  function cross(cx, cy, len, width, fill) { return r(cx - len, cy - width / 2, len * 2, width, 2, fill) + r(cx - width / 2, cy - len, width, len * 2, 2, fill); }
  function ribs(n, px, py, w, step, h, fill) { return times(n, function (i) { return r(px, py + i * step, w, h, 1, fill); }); }
  function led(cx, cy, rad, color) { return c(cx, cy, rad * 3, G([[0, color, .55], [1, color, 0]])) + c(cx, cy, rad, color); }

  /* Handheld tablets share one construction so proportions stay comparable. */
  function tablet(o) {
    var W = o.w, Hh = o.h, J = o.joy, b = o.bezel, a = -W / 2, top = -Hh - 7, R = o.round || 34;
    var sx = a + J + b, sy = top + b, sw = W - 2 * J - 2 * b, sh = Hh - 2 * b;
    return r(-W / 2 + 70, -9, W - 140, 9, 3, '#07080b') +
      r(a + J - 6, top, W - 2 * J + 12, Hh, 8, V('#2a2d36', '#0a0b0f')) +
      r(sx, sy, sw, sh, 4, o.screen) + (o.scene ? g('opacity=".46"', o.scene(sx, sy, sw, sh)) : '') +
      p('M' + sx + ' ' + sy + 'H' + (sx + sw * .46) + 'L' + (sx + sw * .24) + ' ' + (sy + sh) + 'H' + sx + 'Z', '#fff', 'opacity=".07"') +
      p('M' + (a + J) + ' ' + top + 'H' + (a + R) + 'Q' + a + ' ' + top + ' ' + a + ' ' + (top + R) + 'V' + (top + Hh - R) + 'Q' + a + ' ' + (top + Hh) + ' ' + (a + R) + ' ' + (top + Hh) + 'H' + (a + J) + 'Z', o.left) +
      p('M' + (-a - J) + ' ' + top + 'H' + (-a - R) + 'Q' + (-a) + ' ' + top + ' ' + (-a) + ' ' + (top + R) + 'V' + (top + Hh - R) + 'Q' + (-a) + ' ' + (top + Hh) + ' ' + (-a - R) + ' ' + (top + Hh) + 'H' + (-a - J) + 'Z', o.right) +
      (o.rail ? r(a + J - 3, top + 8, 4, Hh - 16, 2, o.rail) + r(-a - J - 1, top + 8, 4, Hh - 16, 2, o.railRight || o.rail) : '') +
      s('M' + (a + R) + ' ' + (top + 1.2) + 'H' + (a + J - 2), '#fff', 1.6, 'opacity=".5"') +
      s('M' + (-a - J + 2) + ' ' + (top + 1.2) + 'H' + (-a - R), '#fff', 1.6, 'opacity=".5"');
  }
  function joyControls(W, Hh, J, ink, cap) {
    var lx = -W / 2 + J * .5, rx = W / 2 - J * .5, top = -Hh - 7;
    return stick(lx, top + Hh * .29, J * .3, ink, cap) + diamond(lx, top + Hh * .68, J * .2, J * .09, ink) +
      diamond(rx, top + Hh * .29, J * .2, J * .09, ink) + stick(rx, top + Hh * .68, J * .3, ink, cap);
  }
  function aurora(a, b) {
    return function (sx, sy, sw, sh) {
      var mx = sx + sw / 2, floor = sy + sh;
      return p('M' + sx + ' ' + floor + 'V' + (floor - sh * .36) + 'Q' + (sx + sw * .3) + ' ' + (sy + sh * .22) + ' ' + mx + ' ' + (floor - sh * .42) + 'T' + (sx + sw) + ' ' + (floor - sh * .55) + 'V' + floor + 'Z', V([0, a, .95], [1, a, .25])) +
        p('M' + sx + ' ' + floor + 'V' + (floor - sh * .16) + 'Q' + (sx + sw * .42) + ' ' + (floor - sh * .5) + ' ' + (sx + sw * .66) + ' ' + (floor - sh * .24) + 'T' + (sx + sw) + ' ' + (floor - sh * .18) + 'V' + floor + 'Z', V([0, b, .95], [1, b, .55])) +
        c(sx + sw * .72, sy + sh * .27, sh * .1, '#fff', 'opacity=".82"');
    };
  }
  function controller(o) {
    return p('M-96 -186H96Q136 -186 152 -146L184 -62Q196 -22 164 -16Q140 -12 122 -44L100 -84H-100L-122 -44Q-140 -12 -164 -16Q-196 -22 -184 -62L-152 -146Q-136 -186 -96 -186Z', o.body) +
      s('M-92 -184H92', '#fff', 2, 'opacity=".55"') +
      p('M-100 -84H100L122 -44Q140 -12 164 -16Q196 -22 184 -62Q176 -40 150 -44Q130 -50 116 -96H-116Q-130 -50 -150 -44Q-176 -40 -184 -62Q-196 -22 -164 -16Q-140 -12 -122 -44Z', '#000', 'opacity=".2"') +
      o.face;
  }

  var heroes = {
    nes: function () {
      return feet(372) + slab(372, 104, 66, 16, V('#a9a8a2', '#e5e3dc'), V('#dedcd5', '#c0beb6'), 3) +
        p('M84 -104L78 -170H128L134 -104Z', V('#111215', '#303136')) +
        r(-186, -56, 372, 56, 3, V('#6f7074', '#494a4e')) +
        r(-186, -58, 372, 3, 0, '#2a2b2e') +
        r(-148, -99, 212, 37, 2, V('#a4a39d', '#8b8a84')) + ribs(3, -136, -92, 188, 8, 3, '#74736d') +
        r(84, -104, 50, 104, 0, V('#2d2e33', '#141518')) + ribs(5, 84, -96, 50, 18, 5, '#050507') +
        r(-166, -40, 46, 20, 3, V('#e9e7e0', '#b6b4ac')) + r(-110, -40, 46, 20, 3, V('#e9e7e0', '#b6b4ac')) +
        led(-178, -30, 4, '#ff4a36') + port(-44, -42, 52, 26) + port(18, -42, 52, 26) +
        r(146, -42, 28, 26, 3, V('#3b3c40', '#2a2b2e'));
    },
    snes: function () {
      return feet(366) + slab(366, 52, 58, 18, V('#9b99a5', '#dad8df'), V('#cfcdd5', '#9e9ca8'), 8) +
        p('M-112 -52L-92 -150Q-90 -158 -80 -158H80Q90 -158 92 -150L112 -52Z', V('#c9c7cf', '#efedf2')) +
        s('M-108 -56H108', '#fff', 1.6, 'opacity=".6"') +
        p('M-66 -142H66L72 -104H-72Z', V('#22232a', '#44454e')) + r(-54, -132, 108, 7, 2, '#050509') +
        p('M-160 -82H-122L-120 -66H-164Z', V('#6c5bb8', '#8d7bd8')) + p('M122 -82H160L164 -66H120Z', V('#6c5bb8', '#8d7bd8')) +
        r(-96, -40, 192, 10, 3, V('#7e7c88', '#94929e')) + r(-96, -26, 192, 10, 3, V('#7e7c88', '#94929e')) +
        port(-168, -42, 54, 26, '#ffffff55') + port(114, -42, 54, 26, '#ffffff55');
    },
    n64: function () {
      return p('M-196 -82Q-188 -112 -148 -118L-80 -126H80L148 -118Q188 -112 196 -82L170 -8Q166 0 156 0H-156Q-166 0 -170 -8Z', V('#3b3f49', '#141519')) +
        p('M-196 -82Q-188 -112 -148 -118L-80 -126H80L148 -118Q188 -112 196 -82L188 -66H-188Z', V('#585d6b', '#2e3038')) +
        p('M-104 -92L-78 -152Q-74 -160 -64 -160H64Q74 -160 78 -152L104 -92Z', V('#2a2c34', '#4a4d59')) +
        p('M-58 -196H58Q64 -196 65 -190L72 -140H-72L-65 -190Q-64 -196 -58 -196Z', V('#7d8491', '#535a66')) + ribs(4, -44, -188, 88, 7, 3, '#3d434e') +
        r(-74, -146, 148, 10, 2, '#07080b') +
        times(4, function (i) { return c(-99 + i * 66, -34, 19, '#ffffff22') + c(-99 + i * 66, -34, 17, V('#050608', '#1e2026')); }) +
        r(-148, -92, 28, 11, 3, '#8c91a0') + r(120, -92, 28, 11, 3, '#8c91a0') + led(-166, -66, 3.5, '#ff4a36');
    },
    gamecube: function () {
      return p('M-58 -240Q-60 -258 -40 -258H40Q60 -258 58 -240L54 -226H36L40 -240H-40L-36 -226H-54Z', V('#8173e4', '#4a3da6')) +
        slab(206, 148, 78, 16, V('#4f43ae', '#8d80e6'), D('#6b5dd0', '#3a2f8a'), 12) +
        e(0, -188, 74, 29, V('#1c1742', '#332b6e')) + e(0, -192, 66, 25, V('#5b4fbd', '#7d71dd')) + e(0, -192, 13, 6, '#c7c0f4') +
        times(4, function (i) { return c(-66 + i * 44, -38, 15, '#ffffff33') + c(-66 + i * 44, -38, 13, V('#0a0a18', '#1f1a44')); }) +
        r(-70, -112, 140, 34, 8, V('#ffffff18', '#ffffff00'));
    },
    wii: function () {
      var body = r(-46, -226, 92, 208, 10, H('#f8fafc', '#e3e8ee', '#b5bcc7')) + p('M-40 -226L-30 -240H30L40 -226Z', V('#c4cbd5', '#f4f6f8')) +
        r(-12, -214, 7, 150, 3, '#10181f') + r(-11, -212, 5, 146, 2, V('#c9f1ff', '#35b8f2')) +
        r(-11, -214, 5, 150, 2, '#5cc8f7', 'opacity=".28"') + c(26, -208, 6, '#9aa5b3') +
        r(14, -60, 22, 26, 4, '#d0d6de') + r(-62, -22, 124, 22, 8, V('#eef1f5', '#a8afba'));
      var remote = g('transform="translate(150 0) rotate(8 0 -60)"',
        r(-26, -176, 52, 172, 18, H('#fafbfd', '#dfe4ea', '#aeb6c2')) + cross(0, -140, 15, 9, '#7b8592') +
        c(0, -106, 10, V('#d6dbe2', '#a2acb8')) + c(0, -52, 6, '#aab3bf') + c(0, -30, 6, '#aab3bf') + led(-14, -16, 2.5, '#49b8f2') + led(0, -16, 2.5, '#49b8f2'));
      return g('transform="translate(-48 0)"', body + remote);
    },
    'wii-u': function () {
      var W = 372, top = -158;
      return g('transform="translate(0 -128)"', slab(300, 70, 22, 8, V('#2a2f39', '#667082'), V('#3a404c', '#0b0d10'), 8) + r(-124, -60, 204, 6, 2, '#8fe1ff') + r(100, -61, 26, 8, 3, '#7b8596')) +
        p('M-' + W / 2 + ' ' + (top + 40) + 'Q-' + W / 2 + ' ' + top + ' -' + (W / 2 - 44) + ' ' + top + 'H' + (W / 2 - 44) + 'Q' + W / 2 + ' ' + top + ' ' + W / 2 + ' ' + (top + 40) + 'V-40Q' + W / 2 + ' -2 ' + (W / 2 - 44) + ' -2H-' + (W / 2 - 44) + 'Q-' + W / 2 + ' -2 -' + W / 2 + ' -40Z', H('#fafbfd', '#eef1f5', '#c3cad4')) +
        s('M-140 -157H140', '#fff', 2, 'opacity=".9"') +
        r(-112, -146, 224, 132, 4, '#0a1117') + r(-104, -138, 208, 116, 3, V('#0d3043', '#1a6c8c')) +
        g('opacity=".46"', aurora('#7fd8f5', '#f2fbff')(-104, -138, 208, 116)) +
        stick(-148, -116, 17, '#6e7785') + cross(-148, -62, 18, 11, '#6e7785') + stick(148, -116, 17, '#6e7785') + diamond(148, -62, 16, 6, '#6e7785');
    },
    switch: function () {
      var o = { w: 392, h: 170, joy: 66, bezel: 15, left: D('#59d8f7', '#15a7dc'), right: D('#ff7e6e', '#ec3b45'), screen: V('#0f1a3a', '#2b2f72'), scene: aurora('#ff6a78', '#35c4ef') };
      return tablet(o) + joyControls(392, 170, 66, '#10141c');
    },
    'switch-oled': function () {
      var o = { w: 392, h: 170, joy: 66, bezel: 7, round: 34, left: H('#ffffff', '#dfe1dc'), right: H('#f0f1ec', '#c9ccc5'), screen: '#02030a', scene: aurora('#ff5fa2', '#ffd36b') };
      return g('transform="translate(92 -14)"', r(-118, -176, 236, 176, 14, H('#f7f7f3', '#d8d9d2', '#a8aaa2')) + r(-84, -16, 168, 12, 3, '#b8bab2')) +
        g('transform="translate(-30 0)"', tablet(o) + joyControls(392, 170, 66, '#20232a', G([[0, '#6a6f7a'], [1, '#2a2d34']], .4, .3, .8)));
    },
    'switch-2': function () {
      var o = { w: 430, h: 184, joy: 66, bezel: 7, round: 30, left: V('#3b3f49', '#191b21'), right: V('#3b3f49', '#191b21'), rail: '#46b7ff', railRight: '#ff5660', screen: V('#0a0f26', '#1d1b52'), scene: aurora('#8a5cff', '#29d3c6') };
      return tablet(o) + joyControls(430, 184, 66, '#0a0b10', G([[0, '#5e6370'], [1, '#1b1d24']], .4, .3, .8)) +
        c(-182, -146, 26, 'none', 'stroke="#46b7ff" stroke-width="3.5" opacity=".95"') + c(182, -71, 26, 'none', 'stroke="#ff5660" stroke-width="3.5" opacity=".95"');
    },
    'steam-deck': function () {
      var o = { w: 468, h: 182, joy: 104, bezel: 10, round: 44, left: V('#3a3e49', '#16181e'), right: V('#3a3e49', '#16181e'), screen: V('#0b1c2c', '#123e5c'), scene: aurora('#38bdf8', '#e0f5ff') };
      var top = -189, lx = -182, rx = 182;
      return tablet(o) +
        stick(lx, top + 50, 22, '#07080b') + cross(lx - 2, top + 112, 17, 10, '#07080b') + r(lx + 12, top + 128, 30, 30, 8, '#0a0b10') +
        stick(rx, top + 50, 22, '#07080b') + diamond(rx, top + 112, 15, 6, '#07080b') + r(rx - 42, top + 128, 30, 30, 8, '#0a0b10') +
        ribs(3, -228, top + 64, 14, 12, 4, '#ffffff14') + ribs(3, 214, top + 64, 14, 12, 4, '#ffffff14');
    },
    ps1: function () {
      return feet(344) + slab(344, 52, 118, 22, V('#868e9c', '#cfd5de'), V('#c6ccd6', '#8f97a6'), 12) +
        e(-34, -112, 96, 40, V('#6d7584', '#a4acba')) + e(-34, -116, 88, 35, V('#e4e8ee', '#b9c0cc')) + e(-34, -116, 15, 6.5, '#7e8796') +
        c(82, -146, 13, V('#e2e6ec', '#a4acba')) + c(118, -102, 13, V('#e2e6ec', '#a4acba')) + c(120, -146, 8, '#7e8796') +
        port(-142, -38, 62, 22, '#ffffff4a') + port(-74, -36, 34, 16, '#ffffff4a') + port(36, -38, 62, 22, '#ffffff4a') + port(104, -36, 34, 16, '#ffffff4a');
    },
    ps2: function () {
      return feet(366) + slab(366, 100, 62, 12, V('#232838', '#59617e'), V('#454c66', '#191c28'), 4) +
        times(6, function (i) { return r(-160 + i * 3, -158 + i * 9.4, 320 - i * 6, 3.5, 1, '#0a0c14'); }) +
        r(-183, -60, 366, 7, 0, '#07080e') + r(-183, -100, 30, 100, 0, V('#1b1f2c', '#0c0e15')) + ribs(5, -183, -93, 30, 18, 7, '#4b5370') +
        r(-140, -91, 282, 22, 2, V('#535b77', '#262a3a')) + r(-132, -81, 266, 4, 1, '#07080e') +
        led(156, -80, 4.5, '#5a92ff') + led(170, -80, 4.5, '#ff5a5a') +
        port(-140, -46, 60, 24, '#ffffff38') + port(-74, -42, 34, 16, '#ffffff38') + port(44, -46, 60, 24, '#ffffff38') + port(110, -42, 34, 16, '#ffffff38');
    },
    ps3: function () {
      var outer = 'M-192 -12V-66Q-192 -86 -166 -94Q-92 -122 0 -122Q92 -122 166 -94Q192 -86 192 -66V-12Q192 0 180 0H-180Q-192 0 -192 -12Z';
      return p(outer, V('#4a4d58', '#1c1e24', '#08090c')) +
        p('M-192 -66Q-192 -86 -166 -94Q-92 -122 0 -122Q92 -122 166 -94Q192 -86 192 -66Q190 -74 164 -82Q92 -108 0 -108Q-92 -108 -164 -82Q-190 -74 -192 -66Z', H('#7c838f', '#ffffff', '#c7ccd5', '#70767f')) +
        p('M-130 -92Q-40 -112 62 -104Q-30 -96 -122 -74Z', '#fff', 'opacity=".12"') +
        r(-136, -62, 214, 7, 3, '#000') + r(-136, -59.5, 214, 2, 1, '#8b92a0') +
        r(112, -68, 56, 16, 5, V('#16181d', '#31343c')) + led(126, -60, 3.5, '#62e696') + led(154, -60, 3.5, '#ff5a5a') +
        r(-168, -26, 336, 3, 1, '#5a5e69') + r(-168, -14, 336, 3, 1, '#383b44');
    },
    ps4: function () {
      return feet(350) + p('M-146 -54L-92 -128H214L172 -54Z', V('#181c26', '#3d4556')) +
        p('M20 -128H118L76 -54H-30Z', V('#050608', '#1a1d26')) +
        p('M-146 -54L-92 -128L-98 -128L-170 -56Z', '#0b0d13') +
        p('M-172 -54H172L164 -32H-180Z', V('#262b37', '#0f1117')) +
        p('M-180 -28H164L172 -4Q170 0 164 0H-184Q-190 0 -188 -4Z', V('#1b1f29', '#08090d')) +
        r(-178, -32, 344, 4, 0, '#2c9bff') + r(-178, -33, 344, 6, 0, '#2c9bff', 'opacity=".28"') +
        s('M-146 -54H172', '#fff', 1.6, 'opacity=".4"');
    },
    ps5: function () {
      var left = 'M-80 -252Q-62 -180 -66 -120Q-70 -60 -56 -18H-18Q-26 -130 -20 -240Z';
      return r(-78, -16, 156, 16, 8, V('#16181f', '#05060a')) +
        r(-26, -244, 52, 230, 4, H('#1a1d27', '#05060b', '#1a1d27')) +
        r(-22, -240, 4, 222, 2, V('#c9e3ff', '#3f8bff')) + r(18, -240, 4, 222, 2, V('#c9e3ff', '#3f8bff')) +
        r(-28, -240, 8, 222, 3, '#3f8bff', 'opacity=".25"') + r(20, -240, 8, 222, 3, '#3f8bff', 'opacity=".25"') +
        p(left, H('#ffffff', '#eceff5', '#b6bdce')) + g('transform="scale(-1 1)"', p(left, H('#fdfdff', '#dfe3ec', '#9aa2b6'))) +
        r(-10, -30, 20, 4, 2, '#6c7486');
    },
    xbox: function () {
      return feet(384) + slab(384, 88, 92, 30, V('#10150f', '#2b3528'), V('#20261d', '#090b08'), 12) +
        p('M-166 -96L-128 -176H-80L0 -130L80 -176H128L166 -96H112L0 -112L-112 -96Z', V('#222b1e', '#3a4733')) +
        e(0, -132, 62, 25, '#0a0d09') + e(0, -135, 50, 20, G([[0, '#d6ff7f'], [.55, '#79d321'], [1, '#2a5c0d']])) + e(-10, -141, 19, 6, '#fff', 'opacity=".32"') +
        r(-128, -74, 200, 16, 3, V('#2f382a', '#14180f')) + r(84, -74, 46, 16, 3, V('#3b4634', '#20261b')) + led(150, -66, 4, '#8aeb2e') +
        times(4, function (i) { return port(-152 + i * 80, -40, 66, 22, '#ffffff1f'); });
    },
    'xbox-360': function () {
      var body = 'M-72 -240Q-46 -232 0 -232Q46 -232 72 -240Q52 -130 74 -14H-74Q-52 -130 -72 -240Z';
      return r(-88, -16, 176, 16, 7, V('#c3c9c0', '#7d857a')) +
        p(body, H('#fcfdf9', '#e5e9e0', '#a9b1a4')) +
        p('M-34 -212Q0 -208 34 -212Q26 -160 34 -110Q0 -106 -34 -110Q-26 -160 -34 -212Z', V('#9aa397', '#c9cfc4')) +
        ribs(7, -24, -200, 48, 12, 4, '#6f786b') +
        c(0, -62, 28, V('#eef1ea', '#b9c0b4')) + c(0, -62, 22, '#1b1f1a') + c(0, -62, 14, V('#fafbf6', '#c6ccc1')) +
        s('M-16 -78A22 22 0 0 1 16 -78', '#9cff4a', 6) + c(0, -80, 16, '#9cff4a', 'opacity=".16"') +
        r(-24, -222, 3, 104, 1, '#ffffff66');
    },
    'xbox-one': function () {
      return feet(394) + slab(394, 74, 76, 14, V('#14171a', '#343a3e'), V('#22262a', '#090a0c'), 4) +
        p('M-182 -74L-168 -150H34L24 -74Z', V('#1a1d20', '#2a2f33')) + times(10, function (i) { return p('M' + (-172 + i * 19.5) + ' -74L' + (-160 + i * 18.6) + ' -146H' + (-152 + i * 18.6) + 'L' + (-162 + i * 19.5) + ' -74Z', '#050608'); }) +
        p('M24 -74L34 -150H170L184 -74Z', V('#0d0f11', '#4a5156')) + p('M60 -146H110L126 -74H70Z', '#fff', 'opacity=".06"') +
        r(-197, -44, 394, 4, 0, '#030405') +
        r(-172, -28, 180, 5, 2, '#000') + r(-172, -26.6, 180, 1.4, 1, '#5b6166') + led(162, -24, 5.5, '#f6fff3');
    },
    'xbox-series-x': function () {
      return slab(142, 196, 54, 14, V('#0a0d0b', '#1f2622'), H('#262c29', '#121614', '#060807'), 6) +
        e(0, -222, 52, 22, '#050706') + e(0, -222, 48, 19, G([[0, '#7dff6a'], [.5, '#2fc23e'], [1, '#0b3a14']])) +
        times(3, function (i) { return e(0, -222, 40 - i * 13, 16 - i * 5, 'none', 'stroke="#061a0a" stroke-width="4"'); }) +
        r(-54, -112, 5, 84, 2, '#030403') + r(-53, -112, 1.5, 84, 1, '#3f4843') + led(50, -178, 5, '#f6fff3');
    },
    'xbox-series-s': function () {
      return r(-120, -4, 240, 8, 3, '#0a0d0b') + p('M-140 -176L-126 -192H126L140 -176Z', V('#b9c2bb', '#f3f6f2')) +
        r(-140, -176, 280, 172, 8, D('#fbfdf9', '#d9dfd9', '#a9b2ab')) + s('M-134 -176H134', '#fff', 2) +
        c(-22, -90, 76, V('#b6beb7', '#eef2ec')) + c(-22, -90, 70, G([[0, '#121512'], [.82, '#0a0c0a'], [1, '#1d221d']])) +
        ring(-22, -90, 56, '#2f3630', 5, 1) + ring(-22, -90, 40, '#2f3630', 5, 1) + ring(-22, -90, 24, '#2f3630', 5, 1) + c(-22, -90, 9, '#2f3630') +
        led(118, -156, 4.5, '#ffffff') + r(92, -28, 34, 8, 3, '#8d968f') + c(118, -156, 2.5, '#59645c');
    },
    genesis: function () {
      return feet(342) + slab(342, 50, 122, 26, V('#0b0c10', '#2b2e36'), V('#1d1f26', '#07080b'), 12) +
        e(0, -118, 124, 50, V('#000', '#16181e')) + e(0, -122, 112, 44, V('#3a3e49', '#1b1d24')) +
        e(0, -122, 88, 33, 'none', 'stroke="#0b0c10" stroke-width="3" opacity=".8"') +
        p('M-66 -144H66L74 -116H-74Z', V('#000', '#22242b')) + r(-54, -136, 108, 6, 2, '#000') +
        r(138, -94, 22, 12, 3, '#d82a30') + r(-160, -94, 22, 12, 3, '#7b7f8b') +
        port(-146, -38, 62, 22, '#ffffff22') + port(-74, -38, 62, 22, '#ffffff22') + r(66, -30, 70, 6, 2, '#000') + r(80, -33, 14, 12, 2, '#d82a30');
    },
    saturn: function () {
      return feet(340) + slab(340, 58, 122, 24, V('#141821', '#3a4050'), V('#2b303d', '#0e1016'), 14) +
        e(0, -118, 104, 43, V('#0a0c11', '#1f232d')) + e(0, -122, 96, 38, V('#3f4655', '#262a35')) + e(0, -122, 22, 8.5, '#0f1218') + e(0, -124, 9, 4, '#5a6274') +
        c(-128, -116, 15, V('#6b7384', '#333845')) + c(128, -116, 15, V('#6b7384', '#333845')) + led(-128, -148, 3.5, '#ffb74a') +
        r(-72, -172, 144, 7, 2, '#07080c') +
        port(-142, -40, 58, 22, '#ffffff22') + port(84, -40, 58, 22, '#ffffff22') + r(-46, -30, 92, 5, 2, '#07080c');
    },
    dreamcast: function () {
      return feet(316, '#6e6a62') + slab(316, 54, 128, 28, V('#b9b6ae', '#f7f5ef'), V('#efece5', '#b4b0a7'), 18) +
        e(0, -120, 102, 42, V('#a6a297', '#d6d3ca')) + e(0, -124, 94, 37, V('#ffffff', '#dcd9d0')) + e(0, -124, 18, 7, '#b4b0a7') +
        c(-122, -112, 11, V('#ffffff', '#bdb9af')) + c(122, -112, 11, V('#ffffff', '#bdb9af')) +
        times(4, function (i) { return port(-126 + i * 66, -36, 54, 20, '#00000026', V('#3f3c36', '#1f1d19')); }) +
        led(142, -44, 4, '#ff8426');
    },
    playstation: function () {
      return controller({ body: V('#f6f7fb', '#b9c1d3'), face: r(-62, -172, 124, 62, 10, V('#1b2030', '#39415a')) + r(-44, -184, 88, 5, 2, '#5aa2ff') + cross(-118, -136, 20, 12, '#2a3043') + diamond(118, -136, 20, 8.5, '#2a3043') + stick(-62, -86, 25) + stick(62, -86, 25) });
    },
    'xbox-family': function () {
      return controller({ body: V('#f3f6f0', '#aab6a8'), face: c(0, -160, 15, V('#b9f27a', '#66b81e')) + stick(-112, -142, 25) + cross(-58, -92, 20, 12, '#2a3028') + stick(62, -92, 25) + diamond(118, -142, 20, 8.5, '#2a3028') });
    },
    nintendo: function () {
      return controller({ body: V('#ff7566', '#c8232f'), face: cross(-118, -138, 20, 12, '#3a1014') + diamond(118, -138, 20, 8.5, '#fff') + stick(-62, -90, 25) + stick(62, -90, 25) + r(-30, -160, 22, 8, 3, '#3a1014') + r(8, -160, 22, 8, 3, '#3a1014') });
    },
    hdmi: function () {
      return s('M0 -44C2 -18 34 -12 92 -12H330', '#090b0d', 22) + s('M0 -44C2 -18 34 -12 92 -12H330', '#333a42', 4, 'opacity=".9"') +
        r(-34, -74, 68, 36, 8, V('#262b32', '#0d0f12')) +
        p('M-82 -166H82Q92 -166 92 -156V-96Q92 -70 66 -70H-66Q-92 -70 -92 -96V-156Q-92 -166 -82 -166Z', H('#3a414b', '#1b1f25', '#0b0d10')) +
        s('M-76 -164H76', '#fff', 2, 'opacity=".32"') +
        p('M-86 -234H86V-190L72 -166H-72L-86 -190Z', H('#eef1f4', '#b7bec8', '#7f8894')) +
        p('M-70 -224H70V-194L60 -178H-60L-70 -194Z', '#0a0c0f') +
        times(9, function (i) { return r(-58 + i * 13, -216, 7, 22, 1, V('#ffe39a', '#c9962f')); });
    }
  };

  /* focus accent; hardware scale; horizontal center */
  var looks = {
    nes: ['#ffb3a6', 1, 346],
    snes: ['#cdc3ff', 1, 346],
    n64: ['#a1ecc9', 1, 346],
    gamecube: ['#c5bbff', 0.82, 346],
    wii: ['#aee8ff', 0.88, 346],
    'wii-u': ['#94e0f8', 0.92, 352],
    switch: ['#f4f0e6', 0.95, 362],
    'switch-oled': ['#f6edd6', 0.94, 364],
    'switch-2': ['#c9d6f5', 0.92, 362],
    'steam-deck': ['#9fe0fd', 0.88, 362],
    ps1: ['#dce3ee', 1, 346],
    ps2: ['#afc1ff', 1, 346],
    ps3: ['#f2c7cf', 1, 346],
    ps4: ['#9ccdff', 1.1, 346],
    ps5: ['#d1dcff', 0.84, 346],
    xbox: ['#c5f58c', 1, 346],
    'xbox-360': ['#d3f6a4', 0.88, 346],
    'xbox-one': ['#afe6c0', 1, 346],
    'xbox-series-x': ['#a6f5ae', 0.86, 346],
    'xbox-series-s': ['#d9f8e8', 1, 346],
    genesis: ['#ffaaa9', 1, 346],
    saturn: ['#f6d29d', 1, 346],
    dreamcast: ['#ffc79d', 1, 346],
    playstation: ['#b8caff', 1, 346],
    'xbox-family': ['#c9f19d', 1, 346],
    nintendo: ['#ffb3b3', 1, 346],
    hdmi: ['#b5e4df', 0.86, 436]
  };
  var BASE = 246, HERO = .84, cache = {};
  function draw(id) {
    if (cache[id]) { return cache[id]; }
    var c0 = looks[id], cx = c0[2] - 14, k = c0[1] * HERO;
    reset();
    var hero = heroes[id]();
    /* The launcher's neutral charcoal card; a soft pool only separates dark hardware. */
    var card = define('linearGradient', 'x1="0" y1=".15" x2="1" y2=".85"', [[0, '#2c2d29'], [.58, '#202321'], [1, '#2a2b27']]);
    var art = r(0, 0, 640, 360, 0, card) +
      e(cx, 142, 250, 150, G([[0, '#f4f1e8', .075], [1, '#f4f1e8', 0]])) +
      e(cx, BASE + 2, 214 * Math.min(1, k + .12), 9, G([[0, '#000', .55], [.7, '#000', .24], [1, '#000', 0]])) +
      '<g opacity=".9" transform="translate(' + cx + ' ' + BASE + ') scale(' + k + ')">' + hero + '</g>';
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" preserveAspectRatio="xMidYMid slice"><defs>' + defs + '</defs>' + art + '</svg>';
    cache[id] = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
    return cache[id];
  }

  var rows = [
    ['switch-2', 'Nintendo Switch 2', 'nintendo', /\b(?:nintendo\s*)?switch\s*2\b/],
    ['switch-oled', 'Nintendo Switch OLED', 'nintendo', /\bswitch\s*(?:[- ]?oled)\b/],
    ['switch', 'Nintendo Switch', 'nintendo', /\bswitch\b/],
    ['wii-u', 'Nintendo Wii U', 'nintendo', /\bwii\s*u\b/],
    ['wii', 'Nintendo Wii', 'nintendo', /\bwii\b/],
    ['gamecube', 'Nintendo GameCube', 'nintendo', /\bgame\s*cube\b/],
    ['n64', 'Nintendo 64', 'nintendo', /\b(?:nintendo\s*64|n64)\b/],
    ['snes', 'Super Nintendo', 'nintendo', /\b(?:snes|super\s*nintendo|super\s*famicom)\b/],
    ['nes', 'Nintendo Entertainment System', 'nintendo', /\b(?:nes|famicom|nintendo\s*entertainment\s*system)\b/],
    ['ps5', 'PlayStation 5', 'playstation', /\b(?:play\s*station|ps)\s*5\b/],
    ['ps4', 'PlayStation 4', 'playstation', /\b(?:play\s*station|ps)\s*4\b/],
    ['ps3', 'PlayStation 3', 'playstation', /\b(?:play\s*station|ps)\s*3\b/],
    ['ps2', 'PlayStation 2', 'playstation', /\b(?:play\s*station|ps)\s*2\b/],
    ['ps1', 'PlayStation 1', 'playstation', /\b(?:play\s*station|ps)\s*(?:1|one)\b/],
    ['xbox-family', 'Xbox Series', 'xbox', /\bxbox\s*series\s*(?:x\s*[\/|&]\s*s|s\s*[\/|&]\s*x)\b/],
    ['xbox-series-x', 'Xbox Series X', 'xbox', /\bxbox\s*series\s*x\b/],
    ['xbox-series-s', 'Xbox Series S', 'xbox', /\bxbox\s*series\s*s\b/],
    ['xbox-360', 'Xbox 360', 'xbox', /\bxbox\s*360\b/],
    ['xbox-one', 'Xbox One', 'xbox', /\bxbox\s*one\b/],
    ['xbox', 'Original Xbox', 'xbox', /\b(?:original\s*xbox|xbox\s*(?:original|classic))\b/],
    ['dreamcast', 'Sega Dreamcast', 'sega', /\bdreamcast\b/],
    ['saturn', 'Sega Saturn', 'sega', /\b(?:sega\s*)?saturn\b/],
    ['genesis', 'Sega Genesis', 'sega', /\b(?:genesis|mega\s*drive)\b/],
    ['steam-deck', 'Steam Deck', 'steam', /\bsteam\s*deck\b/],
    ['playstation', 'PlayStation', 'playstation', /\bplay\s*station\b/],
    ['xbox-family', 'Xbox', 'xbox', /\bxbox\b/],
    ['nintendo', 'Nintendo', 'nintendo', /\bnintendo\b/]
  ];
  function clean(value) {
    if (typeof value !== 'string' || value.length > 512) { return ''; }
    try { value = decodeURIComponent(value); } catch (_) { /* Keep safe literal text if device encoding is malformed. */ }
    return value.replace(/[\u0000-\u001f\u007f]/g, '').trim();
  }
  function get(value) {
    var name = clean(value).toLowerCase().replace(/[®™]/g, '');
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i];
      if (row[3].test(name)) {
        return { model: row[0], name: row[1], family: row[2], accent: looks[row[0]][0], src: draw(row[0]) };
      }
    }
    return null;
  }
  /* Unknown devices stay honest: the tile depicts the connection, not a guessed product. */
  function fallback() { return { model: 'hdmi', accent: looks.hdmi[0], src: draw('hdmi') }; }
  root.HubConsoleArt = { get: get, clean: clean, fallback: fallback, models: rows.map(function (row) { return { id: row[0], name: row[1] }; }) };
  if (typeof module !== 'undefined') { module.exports = root.HubConsoleArt; }
}(typeof window !== 'undefined' ? window : globalThis));
