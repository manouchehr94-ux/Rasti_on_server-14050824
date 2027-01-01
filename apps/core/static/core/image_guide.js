/* RastiSi Unified Responsive Media Guide & Smart Validator
 * - Reads real file bytes (magic bytes + truncation) + naturalWidth/naturalHeight (EXIF-aware in browsers)
 * - Uses centralized validationPolicy from ResponsiveMediaSpec (data-spec)
 * - Evaluates cross-device fallback inside [data-rm-dual-uploader] without requiring duplicate uploads
 * - Provides copy-dimensions button, collapsible "راهنمای بیشتر تصاویر" (closed by default), and live storefront preview
 * - Never blocks saving on non-blocking dimension/ratio warnings; blocks only real format/size/corrupt errors */
(function () {
  'use strict';
  var FA = '۰۱۲۳۴۵۶۷۸۹';
  function fa(n) { return String(n).replace(/[0-9]/g, function (d) { return FA[+d]; }); }
  function num(v, d) { var t = Number(v).toFixed(d === undefined ? 0 : d); if (t.indexOf('.') !== -1) t = t.replace(/0+$/, '').replace(/\.$/, ''); return fa(t).replace('.', '٫'); }
  function mb(bytes) { var t = (bytes / 1048576).toFixed(bytes < 1048576 ? 2 : 1); if (t.indexOf('.') !== -1) t = t.replace(/0+$/, '').replace(/\.$/, ''); return fa(t).replace('.', '٫'); }
  var FORMAT_LABEL = { JPEG: 'JPG', PNG: 'PNG', WEBP: 'WebP', GIF: 'GIF', BMP: 'BMP', TIFF: 'TIFF', ICO: 'ICO', SVG: 'SVG', HEIC: 'HEIC', AVIF: 'AVIF' };
  var POSITIONS = { center: 'وسط', top: 'بالا', bottom: 'پایین', left: 'چپ', right: 'راست' };
  var POS_CSS = { center: 'center', top: 'center top', bottom: 'center bottom', left: 'left center', right: 'right center' };
  var ZOOMS = [1, 1.1, 1.25, 1.5, 1.75];
  function dim(a) { return a[1] ? 'عرض ' + fa(a[0]) + ' × ارتفاع ' + fa(a[1]) + ' پیکسل' : 'عرض ' + fa(a[0]) + ' پیکسل'; }
  function dimCompact(a) { return a[1] ? fa(a[0]) + '×' + fa(a[1]) : 'عرض ' + fa(a[0]); }

  /* نوعِ واقعیِ فایل از بایت‌های ابتدایی (نه از پسوند) — همان چیزی که Pillow در سرور تشخیص می‌دهد */
  function detectFormat(b) {
    function at(i, s) { for (var k = 0; k < s.length; k++) if (b[i + k] !== s.charCodeAt(k)) return false; return true; }
    if (b[0] === 0xFF && b[1] === 0xD8 && b[2] === 0xFF) return 'JPEG';
    if (b[0] === 0x89 && at(1, 'PNG')) return 'PNG';
    if (at(0, 'RIFF') && at(8, 'WEBP')) return 'WEBP';
    if (at(0, 'GIF8')) return 'GIF';
    if (at(0, 'BM')) return 'BMP';
    if ((b[0] === 0x49 && b[1] === 0x49 && b[2] === 0x2A) || (b[0] === 0x4D && b[1] === 0x4D && b[3] === 0x2A)) return 'TIFF';
    if (b[0] === 0 && b[1] === 0 && b[2] === 1 && b[3] === 0) return 'ICO';
    if (at(4, 'ftypavif') || at(4, 'ftypavis')) return 'AVIF';
    if (at(4, 'ftypheic') || at(4, 'ftypheix') || at(4, 'ftypmif1')) return 'HEIC';
    var head = ''; for (var i = 0; i < Math.min(b.length, 64); i++) head += String.fromCharCode(b[i]);
    if (/^\s*(<\?xml|<svg)/i.test(head)) return 'SVG';
    return null;
  }
  function readBytes(blob) {
    return new Promise(function (resolve) {
      var r = new FileReader();
      r.onload = function () { resolve(new Uint8Array(r.result)); };
      r.onerror = function () { resolve(new Uint8Array(0)); };
      r.readAsArrayBuffer(blob);
    });
  }
  function readHead(file) { return readBytes(file.slice(0, 32)); }
  function looksTruncated(format, head, tail, size) {
    if (format === 'JPEG') { for (var i = tail.length - 1; i > 0 && i > tail.length - 8; i--) if (tail[i - 1] === 0xFF && tail[i] === 0xD9) return false; return true; }
    if (format === 'PNG') { var t = ''; for (var k = 0; k < tail.length; k++) t += String.fromCharCode(tail[k]); return t.indexOf('IEND') === -1; }
    if (format === 'WEBP') { var riff = head[4] | (head[5] << 8) | (head[6] << 16) | (head[7] << 24); return riff + 8 > size; }
    return false;
  }
  function analyze(file) {
    return Promise.all([readHead(file), readBytes(file.slice(Math.max(0, file.size - 16)))]).then(function (parts) {
      var head = parts[0];
      return new Promise(function (resolve) {
        var info = { file: file, name: file.name, size: file.size, format: detectFormat(head), ext: ('.' + (file.name.split('.').pop() || '')).toLowerCase(), url: URL.createObjectURL(file) };
        info.truncated = info.format ? looksTruncated(info.format, head, parts[1], file.size) : false;
        var img = new Image();
        img.onload = function () { info.w = img.naturalWidth; info.h = img.naturalHeight; info.ok = true; resolve(info); };
        img.onerror = function () { info.ok = false; resolve(info); };
        img.src = info.url;
      });
    });
  }

  /* ----------------------------------------------------------------------------------------------- سنجش مرکزی */
  function crop(iw, ih, fw, fh, fit, zoom) {
    var s = (fit === 'cover' ? Math.max(fw / iw, fh / ih) : Math.min(fw / iw, fh / ih)) * zoom;
    var vw = Math.min(1, fw / (iw * s)), vh = Math.min(1, fh / (ih * s));
    var drawn = Math.min(1, (iw * s) / fw) * Math.min(1, (ih * s) / fh);
    return { cropped: Math.max(0, 1 - vw * vh), empty: Math.max(0, 1 - drawn) };
  }
  function verdict(spec, info, isFallback) {
    var policy = spec.validationPolicy || {};
    var ratioTol = policy.ratio_tolerance_pct || 0.15;
    var maxCoverWarn = policy.max_cover_crop_warn || 0.18;
    var maxContainWarn = policy.max_contain_empty_warn || 0.35;
    var extHigh = policy.extreme_ratio_high || 4.0;
    var extLow = policy.extreme_ratio_low || 0.25;
    var retinaRatio = policy.retina_ratio_warn || 0.6;
    var lowBpp = policy.low_bitrate_bpp || 0.035;
    var recLabel = spec.recRtl || dim(spec.rec);
    var devName = spec.device === 'mobile' ? 'موبایل' : (spec.device === 'desktop' ? 'دسکتاپ' : 'این جایگاه');

    var errors = [], warns = [], oks = [], infos = [];
    if (!info.ok) { errors.push('این فایل به‌عنوان تصویر خوانده نشد؛ فایل خراب است یا نوعِ آن پشتیبانی نمی‌شود. تصویر JPG، PNG یا WebP بگذارید.'); return { errors: errors, warns: warns, oks: oks, infos: infos }; }
    if (!info.existing) {
      var label = FORMAT_LABEL[info.format] || '';
      if (!info.format || spec.pil.indexOf(info.format) === -1) {
        errors.push('فرمتِ واقعیِ فایل' + (label ? ' «' + label + '»' : '') + ' است و این جایگاه فقط ' + spec.formats.join('، ') + ' می‌پذیرد؛ فایل را با یکی از این فرمت‌ها ذخیره کنید، وگرنه ذخیره نمی‌شود.');
      } else if (spec.exts && spec.exts.indexOf(info.ext) === -1) {
        errors.push('پسوندِ فایل («' + info.ext.replace('.', '') + '») مجاز نیست؛ پسوندِ ' + spec.exts.join('، ').replace(/\./g, '') + ' لازم است.');
      }
      if (info.size > spec.maxBytes) {
        var m = 'حجمِ فایل ' + mb(info.size) + ' مگابایت است و از ' + mb(spec.maxBytes) + ' مگابایت بیشتر است';
        (spec.maxEnforced ? errors : warns).push(m + (spec.maxEnforced ? '؛ ذخیره نمی‌شود. تصویر را فشرده‌تر یا کوچک‌تر ذخیره کنید.' : ' (سایت کندتر می‌شود).'));
      }
      if (info.truncated) errors.push('فایل ناقص یا خراب است (پایانِ فایل نیامده)؛ ذخیره نمی‌شود. دوباره از منبع بگیرید یا خروجی بگیرید.');
    }
    var px = info.w * info.h;
    infos.push('ابعاد فایل: عرض ' + fa(info.w) + ' × ارتفاع ' + fa(info.h) + ' پیکسل');
    if (px > spec.maxPixels) errors.push('ابعاد تصویر بیش از حد بزرگ است (بیش از ' + fa(Math.round(spec.maxPixels / 1e6)) + ' مگاپیکسل)؛ ذخیره نمی‌شود.');

    if (info.w < spec.min[0] || (spec.min[1] && info.h < spec.min[1])) {
      if (spec.device === 'desktop') {
        warns.push('وضوح این تصویر برای نمایش در دسکتاپ پایین است. برای کیفیت بهتر، تصویری با ابعاد پیشنهادی انتخاب کنید (' + recLabel + ').');
      } else if (spec.device === 'mobile') {
        warns.push('وضوح این تصویر برای نمایش در موبایل پایین است. برای کیفیت بهتر، از ابعاد پیشنهادی زیر استفاده کنید: ' + recLabel);
      } else {
        warns.push('وضوح کمتر از حداقلِ ' + dimCompact(spec.min) + ' پیکسل است؛ برای کیفیت بهتر از ابعاد پیشنهادی استفاده کنید (' + recLabel + ').');
      }
    } else if (info.w < spec.rec[0] * retinaRatio) {
      warns.push('برای نمایش شفاف‌تر در نمایشگرهای باکیفیت، تصویر نزدیک به ' + recLabel + ' پیشنهاد می‌شود.');
    }

    var r = info.w / info.h;
    var categoryWithoutFrame = spec.key === 'category_image' && !(spec.frames && spec.frames.length);
    var ratioWarned = false;
    if (!categoryWithoutFrame && (r > extHigh || r < extLow)) {
      warns.push('نسبتِ تصویر (' + num(r, 2) + ' به ۱) بسیار کشیده است و ممکن است در این جایگاه خیلی کوچک یا ناقص دیده شود.');
      ratioWarned = true;
    }
    if ((info.format === 'JPEG' || info.format === 'WEBP') && px > 250000 && info.size / px < Math.min(lowBpp, 0.025)) {
      infos.push('حجم این فایل نسبت به ابعادش کم است (برای طرح‌های ساده و پس‌زمینهٔ یکدست طبیعی است)؛ کیفیت آن را در پیش‌نمایش بررسی کنید.');
    }

    var evalFrames = (spec.frames && spec.frames.length) ? spec.frames : [];
    if (!evalFrames.length && !spec.free && !categoryWithoutFrame) {
      var fallbackRatio = (spec.ratio && spec.ratio[0] && spec.ratio[1])
        ? (spec.ratio[0] / spec.ratio[1])
        : ((spec.rec && spec.rec[0] && spec.rec[1]) ? (spec.rec[0] / spec.rec[1]) : 0);
      if (fallbackRatio > 0) {
        evalFrames = [{
          ratio: fallbackRatio,
          fit: spec.contain ? 'contain' : 'cover',
          zoom: 1,
          shape: spec.key === 'story_item' ? 'circle' : 'rect',
          free: false
        }];
      }
    }
    evalFrames.forEach(function (f) {
      if (f.shape === 'circle' || f.free || ratioWarned) return;
      var effectiveFit = isFallback && !f.fit_explicit ? 'contain' : f.fit;
      var effectiveZoom = isFallback ? 1 : (f.zoom && f.zoom > 0 ? f.zoom : 1);
      var c = crop(info.w, info.h, f.ratio, 1, effectiveFit, effectiveZoom);
      var relDiff = Math.abs(r - f.ratio) / f.ratio;
      if (relDiff <= ratioTol) return;
      if (isFallback && !f.fit_explicit) {
        if (c.empty > maxContainWarn) {
          warns.push('این تصویر برای نمایش در ' + devName + ' مناسب نیست و ممکن است بسیار کوچک دیده شود. برای نمایش بهتر، از ابعاد پیشنهادی زیر استفاده کنید: ' + recLabel);
          ratioWarned = true;
        }
      } else if (effectiveFit === 'cover' && c.cropped > maxCoverWarn) {
        warns.push('نسبت ابعاد این تصویر با کادر ' + devName + ' هماهنگ نیست و ممکن است حدود ' + fa(Math.round(c.cropped * 100)) + '٪ از لبه‌ها بریده شود. ابعاد پیشنهادی: ' + recLabel);
        ratioWarned = true;
      } else if (effectiveFit === 'contain') {
        if (c.empty > maxContainWarn) {
          warns.push('نسبت ابعاد این تصویر با کادر ' + devName + ' تفاوت زیادی دارد و ممکن است بسیار کوچک دیده شود (کل تصویر بدون برش نمایش داده می‌شود). ابعاد پیشنهادی: ' + recLabel);
          ratioWarned = true;
        } else if (effectiveZoom > 1 && c.cropped > maxCoverWarn) {
          warns.push('نسبت ابعاد این تصویر با کادر ' + devName + ' و بزرگ‌نمایی فعلی هماهنگ نیست و ممکن است حدود ' + fa(Math.round(c.cropped * 100)) + '٪ از لبه‌ها بریده شود. ابعاد پیشنهادی: ' + recLabel);
          ratioWarned = true;
        }
      }
    });

    if (spec.displayMaxEdge && Math.max(info.w, info.h) > spec.displayMaxEdge) {
      warns.unshift('تغییر اندازهٔ نمایش — تصویر ' + dimCompact([info.w, info.h]) + ' پیکسل است. نسخهٔ نمایشی با ضلعِ بلند حداکثر ' + fa(spec.displayMaxEdge) + ' پیکسل ساخته می‌شود و فایلِ اصلی جداگانه نگه داشته می‌شود.');
    }
    if (!errors.length && !warns.length) {
      oks.push(isFallback
        ? 'تصویر جایگزین برای نمایش ایمن در ' + devName + ' مناسب است.'
        : 'تصویر شما با ابعاد پیشنهادی این جایگاه سازگار است.');
    }
    return { errors: errors, warns: warns, oks: oks, infos: infos };
  }

  /* ----------------------------------------------------------------------------------------------- رابط */
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  function listOf(cls, items) { return items.map(function (t) { return el('p', cls, t); }); }

  function formOverlayText(guide) {
    var form = guide.closest('form');
    if (!form) return null;
    var titleEl = form.querySelector('input[name="title"]');
    var subEl = form.querySelector('input[name="subtitle"], input[name="description"]');
    var btnEl = form.querySelector('input[name="button_label"]');
    var showBtn = form.querySelector('input[name="show_button"]');
    var t = titleEl && titleEl.value ? titleEl.value.trim() : '';
    var s = subEl && subEl.value ? subEl.value.trim() : '';
    var b = (showBtn && showBtn.checked && btnEl && btnEl.value) ? btnEl.value.trim() : '';
    if (!t && !s && !b) return null;
    return { title: t, sub: s, btn: b };
  }

  function renderPreview(host, guide, spec, info, isFallback) {
    var frames = spec.frames && spec.frames.length
      ? spec.frames
      : [{ label: spec.device === 'mobile' ? 'نمایش موبایل' : (spec.device === 'desktop' ? 'نمایش دسکتاپ' : 'کادر پیشنهادی'), ratio: spec.ratio[0] / spec.ratio[1], fit: (spec.contain || isFallback) ? 'contain' : 'cover', pos: 'center', zoom: 1, shape: spec.key === 'story_item' ? 'circle' : 'rect', approx: false, used_by: [] }];
    var categoryWithoutFrame = spec.key === 'category_image' && !(spec.frames && spec.frames.length);
    if (categoryWithoutFrame) {
      frames = [{ label: 'خود تصویر', ratio: info.w / info.h, fit: 'contain', pos: 'center', zoom: 1, shape: 'rect', approx: false, used_by: [] }];
    }
    var box = el('div', 'imgguide-preview');
    var heading = spec.device === 'mobile' ? 'پیش‌نمایش موبایل (پیش از ذخیره)' : (spec.device === 'desktop' ? 'پیش‌نمایش دسکتاپ (پیش از ذخیره)' : 'پیش‌نمایش در فروشگاه شما (پیش از ذخیره)');
    if (categoryWithoutFrame) heading = 'پیش‌نمایش فایل — در قالب فعلی قاب تصویری دسته‌بندی شناسایی نشده است';
    box.appendChild(el('h4', 'imgguide-h', heading));

    var grid = el('div', 'imgguide-tiles');
    box.appendChild(grid);
    var overlay = (spec.device === 'desktop' || spec.device === 'mobile') ? formOverlayText(guide) : null;

    frames.slice(0, 2).forEach(function (f) {
      var tile = el('figure', 'imgguide-tile');
      var frame = el('div', 'imgguide-frame' + (f.shape === 'circle' ? ' is-circle' : ''));
      var fit = isFallback && !f.fit_explicit ? 'contain' : (f.fit || (spec.contain ? 'contain' : 'cover'));
      var pos = f.pos || 'center';
      var zoom = isFallback ? 1 : (f.zoom || 1);
      var frameRatio = (f.free ? (info.w / info.h) : f.ratio) || 1;
      var maxW = spec.device === 'mobile' ? 210 : (frameRatio >= 2 ? 340 : 260);
      var maxH = 220;
      var boundedW = Math.max(64, Math.min(maxW, Math.round(maxH * frameRatio)));
      frame.style.aspectRatio = String(frameRatio);
      frame.style.width = 'min(100%, ' + boundedW + 'px)';
      frame.style.height = 'auto';
      frame.setAttribute('data-target-ratio', String(Number(frameRatio).toFixed(4)));
      var img = el('img');
      img.src = info.url;
      img.alt = 'پیش‌نمایش ' + f.label;
      img.decoding = 'async';
      img.style.objectFit = fit;
      img.style.objectPosition = POS_CSS[pos] || 'center';
      if (zoom !== 1) {
        img.style.transform = 'scale(' + zoom + ')';
        img.style.transformOrigin = POS_CSS[pos] || 'center';
      }
      frame.appendChild(img);
      if (overlay && f.preview_layout !== "single_banner_image") {
        var ov = el('div', 'imgguide-overlay-sim');
        if (overlay.title) ov.appendChild(el('strong', '', overlay.title));
        if (overlay.sub) ov.appendChild(el('div', '', overlay.sub));
        if (overlay.btn) ov.appendChild(el('span', '', overlay.btn));
        frame.appendChild(ov);
      }
      var cap = el('figcaption', 'imgguide-cap');
      cap.appendChild(el('strong', '', f.label + ' · ' + (f.free ? 'ارتفاع آزاد' : num(f.ratio, 2) + ':۱' + (f.approx ? ' (تقریبی)' : ''))));
      var c = crop(info.w, info.h, frameRatio, 1, fit, zoom);
      var statText = isFallback && !f.fit_explicit
        ? 'نمایش کامل و ایمن (بدون برش ناخواسته)'
        : (fit === 'cover' && c.cropped > 0.02 ? 'پر کردن قاب (حدود ' + fa(Math.round(c.cropped * 100)) + '٪ برش لبه)' : 'نمایش کامل تصویر');
      cap.appendChild(el('span', 'imgguide-stat', statText));
      tile.appendChild(frame);
      tile.appendChild(cap);
      grid.appendChild(tile);
    });
    host.appendChild(box);
  }

  function showFile(guide, spec, info, isFallback) {
    var live = guide.querySelector('.imgguide-live');
    Array.prototype.slice.call(live.querySelectorAll('.imgguide-detail')).forEach(function (n) { n.remove(); });
    var detail = el('div', 'imgguide-detail' + (spec.key === 'category_image' ? ' imgguide-detail--category' : ''));
    var infoBox = el('div', 'imgguide-detail-info');
    detail.appendChild(infoBox);
    if (isFallback) {
      detail.setAttribute('data-fallback-preview', 'true');
      infoBox.appendChild(el('span', 'imgguide-fallback-badge', 'ارزیابی خودکار تصویر جایگزین'));
    }
    var v = verdict(spec, info, isFallback);
    if (!isFallback) {
      if (info.existing) {
        infoBox.appendChild(el('p', 'imgguide-file', 'تصویر فعلی — ' + fa(info.w) + '×' + fa(info.h) + ' پیکسل'));
      } else {
        var fp = el('p', 'imgguide-file');
        var bdi = document.createElement('bdi');
        bdi.dir = 'ltr';
        bdi.textContent = info.name;
        fp.appendChild(bdi);
        fp.appendChild(document.createTextNode(' — ' + (FORMAT_LABEL[info.format] || 'نامشخص') + ' — ' + mb(info.size) + ' مگابایت'));
        infoBox.appendChild(fp);
      }
    }
    listOf('imgguide-bad', v.errors.map(function (t) { return '⛔ خطای مانع ذخیره — ' + t; })).concat(
      listOf('imgguide-warn', v.warns.map(function (t) { return '⚠ هشدار — ' + t; })),
      listOf('imgguide-ok', v.oks.map(function (t) { return '✓ ' + t; })),
      listOf('imgguide-info', v.infos)
    ).forEach(function (n) { infoBox.appendChild(n); });
    live.appendChild(detail);
    guide.setAttribute('data-state', v.errors.length ? 'error' : (v.warns.length ? 'warn' : 'ok'));
    if (info.ok && !v.errors.length) renderPreview(detail, guide, spec, info, isFallback);
  }

  function setSpec(guide, open) {
    var t = guide.querySelector('.imgguide-toggle'), body = guide.querySelector('.imgguide-spec-body');
    if (!t || !body) return;
    t.setAttribute('aria-expanded', String(open));
    body.hidden = !open;
  }

  function copyText(text, btn) {
    function done() {
      var orig = btn.getAttribute('data-orig-label') || btn.textContent;
      btn.setAttribute('data-orig-label', orig);
      btn.setAttribute('data-copied', 'true');
      btn.textContent = 'کپی شد ✓';
      clearTimeout(btn._copyTimer);
      btn._copyTimer = setTimeout(function () {
        btn.removeAttribute('data-copied');
        btn.textContent = orig;
      }, 1800);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(function () { fallbackCopy(text); done(); });
    } else {
      fallbackCopy(text);
      done();
    }
  }
  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) { /* noop */ }
    document.body.removeChild(ta);
  }

  document.addEventListener('click', function (e) {
    var copyBtn = e.target && e.target.closest ? e.target.closest('.imgguide-copy') : null;
    if (copyBtn) {
      copyText(copyBtn.getAttribute('data-copy-dim') || '', copyBtn);
      return;
    }
    var t = e.target && e.target.closest ? e.target.closest('.imgguide-toggle') : null;
    if (t) setSpec(t.closest('[data-image-guide]'), t.getAttribute('aria-expanded') !== 'true');
  });

  function getCardRemoveCheckbox(guide) {
    var card = guide.closest('.rm-card') || guide.closest('.form-group') || guide.parentElement;
    return card ? card.querySelector('input[type="checkbox"][name^="remove_"]') : null;
  }

  function readExistingInfo(guide) {
    var card = guide.closest('.rm-card') || guide.closest('.form-group') || guide.parentElement;
    if (!card) return null;
    var rmCb = getCardRemoveCheckbox(guide);
    if (rmCb && rmCb.checked) return null;
    var img = card.querySelector('.rm-current-wrap img, .media-current-img, img[data-rm-existing]');
    if (!img) return null;
    var url = img.currentSrc || img.getAttribute('src') || '';
    if (!url) return null;
    if (img.complete && img.naturalWidth > 0 && img.naturalHeight > 0) {
      return { ok: true, existing: true, w: img.naturalWidth, h: img.naturalHeight, url: url, name: 'تصویر فعلی', format: null, size: 0 };
    }
    return null;
  }

  function effectiveInfo(guide) {
    if (guide._activeInfo && guide._activeInfo.ok) return guide._activeInfo;
    return readExistingInfo(guide);
  }

  function clearLive(guide) {
    var live = guide.querySelector('.imgguide-live');
    if (live) { while (live.firstChild) live.removeChild(live.firstChild); }
    guide.removeAttribute('data-state');
    guide.removeAttribute('data-own-error');
  }

  function reconcileDual(dual) {
    if (!dual) return;
    var guides = Array.prototype.slice.call(dual.querySelectorAll('[data-image-guide]'));
    if (guides.length < 2) return;
    guides.forEach(function (g) {
      var spec; try { spec = JSON.parse(g.getAttribute('data-spec')); } catch (e) { return; }
      if (!spec.peerSlot) return;
      var peer = dual.querySelector('[data-image-guide="' + spec.peerSlot + '"]');
      if (!peer) return;
      var own = effectiveInfo(g);
      var peerInfo = effectiveInfo(peer);
      // Do not overwrite an active invalid-file error banner on self
      var hasErrorBanner = g.getAttribute('data-own-error') === '1';
      if (own) {
        if (!hasErrorBanner && (!g._activeInfo || own.existing)) {
          clearLive(g);
          showFile(g, spec, own, false);
        }
      } else if (peerInfo) {
        if (!hasErrorBanner) {
          clearLive(g);
          showFile(g, spec, peerInfo, true);
        }
      } else {
        if (!hasErrorBanner) clearLive(g);
      }
    });
  }

  function updatePeerFallback(guide, info) {
    guide._activeInfo = (info && info.ok) ? info : null;
    var dual = guide.closest('[data-rm-dual-uploader]');
    if (dual) {
      reconcileDual(dual);
      return;
    }
    // Single-card fallback cleanup if not in a dual container
    if (!info || !info.ok) {
      var existing = readExistingInfo(guide);
      if (existing && guide.getAttribute('data-state') !== 'error') {
        var spec; try { spec = JSON.parse(guide.getAttribute('data-spec')); } catch (e) { return; }
        clearLive(guide);
        showFile(guide, spec, existing, false);
      }
    }
  }

  function updatePickerVisual(input) {
    var wrap = input && input.closest ? input.closest('.rm-picker') : null;
    if (!wrap) return;
    var btn = wrap.querySelector('.rm-picker-btn');
    var nameEl = wrap.querySelector('.rm-picker-name');
    var sizeEl = wrap.querySelector('.rm-picker-size');
    var clearBtn = wrap.querySelector('.rm-picker-clear');
    var files = input.files ? Array.prototype.slice.call(input.files) : [];
    if (!files.length) {
      if (btn) btn.textContent = input.multiple ? 'انتخاب تصاویر' : 'انتخاب تصویر';
      if (nameEl) { nameEl.textContent = 'هنوز فایلی انتخاب نشده است'; }
      if (sizeEl) sizeEl.textContent = '';
      if (clearBtn) clearBtn.hidden = true;
    } else if (files.length === 1) {
      if (btn) btn.textContent = 'تغییر تصویر';
      if (nameEl) {
        nameEl.textContent = '';
        var bdi = document.createElement('bdi');
        bdi.dir = 'ltr';
        bdi.textContent = files[0].name;
        nameEl.appendChild(bdi);
        nameEl.title = files[0].name;
      }
      if (sizeEl) sizeEl.textContent = '(' + mb(files[0].size) + ' مگابایت)';
      if (clearBtn) clearBtn.hidden = false;
    } else {
      if (btn) btn.textContent = 'تغییر تصاویر';
      if (nameEl) nameEl.textContent = fa(files.length) + ' فایل انتخاب شد';
      if (sizeEl) sizeEl.textContent = '';
      if (clearBtn) clearBtn.hidden = false;
    }
  }

  function enhanceFilePickers(root) {
    var scope = root || document;
    var inputs = scope.querySelectorAll('input[type="file"]');
    Array.prototype.forEach.call(inputs, function (input) {
      if (input.closest('.dropzone') || input.style.display === 'none') return;
      if (input.getAttribute('data-rm-picker-bound') === '1') {
        updatePickerVisual(input);
        return;
      }
      var container = input.closest('.rm-card, .form-group, [data-rm-dual-uploader], form');
      var hasGuide = container && container.querySelector('[data-image-guide]');
      if (!hasGuide && !input.hasAttribute('data-rm-file-picker')) return;
      input.setAttribute('data-rm-picker-bound', '1');
      var wrap = el('div', 'rm-picker');
      var btn = el('button', 'rm-picker-btn', input.multiple ? 'انتخاب تصاویر' : 'انتخاب تصویر');
      btn.type = 'button';
      var meta = el('div', 'rm-picker-meta');
      var nameEl = el('span', 'rm-picker-name', 'هنوز فایلی انتخاب نشده است');
      var sizeEl = el('span', 'rm-picker-size', '');
      var clearBtn = el('button', 'rm-picker-clear', 'حذف انتخاب');
      clearBtn.type = 'button';
      clearBtn.hidden = true;
      meta.appendChild(nameEl);
      meta.appendChild(sizeEl);
      input.parentNode.insertBefore(wrap, input);
      input.classList.add('rm-picker-input');
      wrap.appendChild(input);
      wrap.appendChild(btn);
      wrap.appendChild(meta);
      wrap.appendChild(clearBtn);
      btn.addEventListener('click', function () { input.click(); });
      clearBtn.addEventListener('click', function () {
        input.value = '';
        updatePickerVisual(input);
        input.dispatchEvent(new Event('change', { bubbles: true }));
      });
      input.addEventListener('change', function () { updatePickerVisual(input); });
      updatePickerVisual(input);
    });
  }

  function initExistingGuides(root) {
    var scope = root || document;
    enhanceFilePickers(scope);
    Array.prototype.forEach.call(scope.querySelectorAll('[data-rm-dual-uploader]'), function (dual) {
      var imgs = dual.querySelectorAll('.rm-current-wrap img, .media-current-img, img[data-rm-existing]');
      Array.prototype.forEach.call(imgs, function (img) {
        if (!img.complete) {
          img.addEventListener('load', function () { reconcileDual(dual); }, { once: true });
        }
      });
      reconcileDual(dual);
    });
  }

  function handle(guide, input) {
    var spec; try { spec = JSON.parse(guide.getAttribute('data-spec')); } catch (e) { return; }
    var live = guide.querySelector('.imgguide-live');
    (guide._urls || []).forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) { /* noop */ } });
    guide._urls = [];
    while (live.firstChild) live.removeChild(live.firstChild);
    guide.removeAttribute('data-state');
    guide.removeAttribute('data-own-error');
    var seq = guide._seq = (guide._seq || 0) + 1;
    var files = input.files ? Array.prototype.slice.call(input.files) : [];
    var confirmed = guide.hasAttribute('data-confirm-event');
    if (confirmed) setTransferStatus(guide, files.length ? 'analysis' : '', files.length ? 'در حال بررسی فایل‌های انتخاب‌شده…' : '');
    if (!files.length) {
      updatePeerFallback(guide, null);
      return;
    }
    var infos = [];
    files.reduce(function (chain, file) {
      return chain.then(function () {
        if (guide._seq !== seq) return;
        return analyze(file).then(function (info) { infos.push(info); });
      });
    }, Promise.resolve()).then(function () {
      if (guide._seq !== seq) { infos.forEach(function (i) { try { URL.revokeObjectURL(i.url); } catch (e) { /* noop */ } }); return; }
      infos.forEach(function (i) { guide._urls.push(i.url); });
      if (input.multiple || files.length > 1) {
        var grid = el('div', 'imgguide-gallery-grid'); grid.setAttribute('role', 'group'); grid.setAttribute('aria-label', 'تصاویر انتخاب‌شده پیش از ذخیره');
        var bad = 0, warn = 0, firstValidIdx = -1;
        var cards = [];
        infos.forEach(function (info, idx) {
          var v = verdict(spec, info, false);
          var stateKey = v.errors.length ? 'bad' : (v.warns.length ? 'warn' : 'ok');
          if (stateKey === 'bad') bad += 1;
          else {
            if (stateKey === 'warn') warn += 1;
            if (firstValidIdx === -1) firstValidIdx = idx;
          }
          var card = el('div', 'imgguide-thumb-card imgguide-thumb-card--' + stateKey + (idx === 0 ? ' is-active' : ''));
          card.setAttribute('data-thumb-index', String(idx));
          card.setAttribute('tabindex', '0');
          card.title = v.errors.concat(v.warns).join(' | ') || 'مناسب';

          var media = el('div', 'imgguide-thumb-media');
          if (info.ok && info.url) {
            var thumbImg = document.createElement('img');
            thumbImg.src = info.url;
            thumbImg.alt = info.name;
            media.appendChild(thumbImg);
          } else {
            media.appendChild(el('span', 'imgguide-bad', '⛔'));
          }
          var hasExistingCover = (
            guide.getAttribute('data-has-existing-cover') === 'true' ||
            !!document.querySelector('#productImagesList .img-manage-item.is-cover')
          );
          if (idx === firstValidIdx && confirmed && !hasExistingCover) {
            media.appendChild(el('span', 'imgguide-thumb-cover', 'کاور پیشنهادی'));
          }
          var rmBtn = el('button', 'imgguide-thumb-remove', '×');
          rmBtn.type = 'button';
          rmBtn.setAttribute('aria-label', 'حذف ' + info.name);
          rmBtn.title = 'حذف از فهرست انتخاب';
          rmBtn.addEventListener('click', function (ev) {
            ev.stopPropagation();
            if (typeof DataTransfer === 'undefined') return;
            var dt = new DataTransfer();
            infos.forEach(function (other, oIdx) {
              if (oIdx !== idx) dt.items.add(other.file);
            });
            input.files = dt.files;
            updatePickerVisual(input);
            input.dispatchEvent(new Event('change', { bubbles: true }));
          });
          media.appendChild(rmBtn);
          card.appendChild(media);

          var nameDiv = el('div', 'imgguide-thumb-name');
          var nbdi = document.createElement('bdi');
          nbdi.dir = 'ltr';
          nbdi.textContent = info.name;
          nameDiv.appendChild(nbdi);
          card.appendChild(nameDiv);

          var metaDiv = el('div', 'imgguide-thumb-meta');
          metaDiv.appendChild(el('span', '', info.ok ? (fa(info.w) + '×' + fa(info.h)) : 'نامعتبر'));
          metaDiv.appendChild(el('span', '', mb(info.size) + ' مگ'));
          card.appendChild(metaDiv);

          card.appendChild(el('span', 'imgguide-thumb-status imgguide-thumb-status--' + stateKey, stateKey === 'bad' ? '⛔ نامعتبر' : (stateKey === 'warn' ? '⚠ هشدار' : '✓ مناسب')));

          function activateCard() {
            cards.forEach(function (c) { c.classList.remove('is-active'); });
            card.classList.add('is-active');
            showFile(guide, spec, info, false);
          }
          card.addEventListener('click', activateCard);
          card.addEventListener('keydown', function (ev) {
            if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); activateCard(); }
          });
          cards.push(card);
          grid.appendChild(card);
        });
        var head = el('div', 'imgguide-gallery-head');
        head.appendChild(el('span', '', fa(files.length) + ' تصویر انتخاب شد: ' + fa(files.length - bad - warn) + ' مناسب، ' + fa(warn) + ' با هشدار، ' + fa(bad) + ' نامعتبر.'));
        live.appendChild(head);
        live.appendChild(grid);
        if (files.length > 1) {
          live.appendChild(el('p', 'imgguide-slot-note', 'پیش‌نمایش پایین، نحوهٔ نمایشِ تصویرِ انتخاب‌شدهٔ بالا را در جایگاه‌های مختلف فروشگاه (صفحهٔ کالا و کارت فهرست) نشان می‌دهد.'));
        }
      }
      showFile(guide, spec, infos[0], false);
      if (confirmed) {
        setTransferStatus(guide, '', '');
        addActions(guide, spec, input, infos);
      } else if (infos.some(function (i) { return verdict(spec, i, false).errors.length > 0; })) {
        input.value = '';
        var live2 = guide.querySelector('.imgguide-live');
        guide.setAttribute('data-own-error', '1');
        live2.insertBefore(el('p', 'imgguide-bad imgguide-blocked', 'این فایل ارسال نمی‌شود و تصویرِ فعلی تغییری نمی‌کند. تصویر معتبر دیگری انتخاب کنید.'), live2.firstChild);
        updatePeerFallback(guide, null);
      } else {
        updatePeerFallback(guide, infos[0]);
      }
    }).catch(function () {
      infos.forEach(function (info) { URL.revokeObjectURL(info.url); });
      if (confirmed && guide._seq === seq) {
        resetGuide(guide);
        setTransferStatus(guide, 'error', 'بررسی فایل‌ها انجام نشد. دوباره فایل‌ها را انتخاب کنید.');
      }
    });
  }

  /* فرمِ آپلودِ فوریِ کالا (htmx): ارسال تا «ذخیره» به تعویق می‌افتد و فقط تصویرهای معتبر فرستاده می‌شود؛ فایل‌های نامعتبر هرگز ارسال نمی‌شوند. */
  function resetGuide(guide) {
    var live = guide.querySelector('.imgguide-live');
    (guide._urls || []).forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) { /* noop */ } });
    guide._urls = [];
    while (live.firstChild) live.removeChild(live.firstChild);
    guide.removeAttribute('data-state');
    guide.removeAttribute('data-own-error');
    setSpec(guide, false);
  }
  var upload = null;
  var galleryRequests = new Set();

  function setTransferStatus(guide, phase, message, fraction) {
    var status = guide.querySelector('.imgguide-transfer');
    var progress = status.querySelector('progress');
    status.hidden = !phase;
    status.dataset.phase = phase;
    status.querySelector('p').textContent = message;
    progress.hidden = phase !== 'upload';
    if (fraction === undefined) progress.removeAttribute('value');
    else progress.value = fraction;
  }

  function addActions(guide, spec, input, infos) {
    var live = guide.querySelector('.imgguide-live');
    var good = infos.filter(function (info) { return !verdict(spec, info, false).errors.length; });
    var warnings = good.filter(function (info) { return verdict(spec, info, false).warns.length; }).length;
    var bad = infos.length - good.length;
    var bar = el('div', 'imgguide-actions');
    if (bad) bar.appendChild(el('p', 'imgguide-bad', '⛔ ' + fa(bad) + ' تصویر نامعتبر است و ارسال نمی‌شود.'));
    if (warnings) bar.appendChild(el('p', 'imgguide-warn', '⚠ ' + fa(warnings) + ' تصویر هشدار دارد و قابل ذخیره است.'));
    var save = el('button', 'btn btn-primary btn-sm', 'ذخیرهٔ ' + fa(good.length) + ' تصویر');
    save.type = 'button';
    save.disabled = !good.length;
    var cancel = el('button', 'btn btn-ghost btn-sm', 'انصراف');
    cancel.type = 'button';
    var pending = [];

    save.addEventListener('click', function () {
      if (upload || save.disabled) return;
      var source = input.hasAttribute('hx-post') ? input : input.form;
      var gallery = document.getElementById('productImagesList');
      if (!gallery || galleryRequests.size) {
        setTransferStatus(guide, 'error', 'ابتدا منتظر پایان به‌روزرسانی گالری بمانید و سپس دوباره تلاش کنید.');
        return;
      }
      if (!pending.length) {
        pending = good.map(function (info) {
          var bytes = crypto.getRandomValues(new Uint8Array(16));
          return { file: info.file, token: Array.from(bytes, function (n) { return n.toString(16).padStart(2, '0'); }).join('') };
        });
      }
      var selection = input.files;
      var files = new DataTransfer();
      pending.forEach(function (entry) { files.items.add(entry.file); });
      input.disabled = false;
      input.files = files.files;

      var attempt = { source: source, gallery: gallery, guide: guide, input: input, pending: pending, xhr: null };
      upload = attempt;
      attempt.finish = function (result, message) {
        upload = null;
        input.disabled = false;
        attempt.controls.forEach(function (control) { control.disabled = false; });
        gallery.inert = false;
        document.body.removeAttribute('data-product-image-uploading');
        cancel.disabled = false;
        if (!result) {
          input.files = selection;
          save.disabled = false;
          save.textContent = 'بررسی نتیجه و تلاش دوباره';
          setTransferStatus(guide, 'error', message + ' برای بررسی نتیجه و ارسال دوبارهٔ همین فایل‌ها، دکمهٔ تلاش دوباره را بزنید.');
          return;
        }

        var saved = new Set(result.saved);
        pending = pending.filter(function (_, index) { return !saved.has(index); });
        var remaining = new DataTransfer();
        pending.forEach(function (entry) { remaining.items.add(entry.file); });
        input.files = remaining.files;
        if (pending.length) {
          save.disabled = false;
          save.textContent = 'تلاش دوباره برای ' + fa(pending.length) + ' تصویر';
          message = '⚠ ' + fa(saved.size) + ' تصویر ذخیره شد؛ ' + fa(pending.length) + ' تصویر ذخیره نشد. ' +
            pending.map(function (entry) { return entry.file.name; }).join('، ');
        } else {
          input.value = '';
          updatePickerVisual(input);
          resetGuide(guide);
          message = '✓ ' + fa(saved.size) + ' تصویر ذخیره شد.';
        }
        setTransferStatus(guide, pending.length ? 'error' : 'success', message);
      };

      save.disabled = cancel.disabled = true;
      attempt.controls = Array.from(document.querySelectorAll('#productSaveForm button[type="submit"], [data-image-modal-close]'))
        .filter(function (control) { return !control.disabled; });
      attempt.controls.forEach(function (control) { control.disabled = true; });
      gallery.inert = true;
      document.body.setAttribute('data-product-image-uploading', '');
      setTransferStatus(guide, 'upload', 'در حال ارسال تصاویر…');
      input.dispatchEvent(new CustomEvent(guide.getAttribute('data-confirm-event'), { bubbles: true }));
      if (upload === attempt && !attempt.xhr) {
        attempt.finish(null, 'ارسال تصاویر آغاز نشد.');
      }
    });
    cancel.addEventListener('click', function () {
      input.value = '';
      resetGuide(guide);
      setTransferStatus(guide, '', '');
    });
    bar.appendChild(save);
    bar.appendChild(cancel);
    live.appendChild(bar);
  }

  function ownRequest(detail) { return upload && detail.xhr === upload.xhr && detail.elt === upload.source; }
  function initiatingRequest(detail) { return upload && !upload.xhr && detail.elt === upload.source && detail.target === upload.gallery; }

  document.addEventListener('htmx:configRequest', function (e) {
    if (initiatingRequest(e.detail)) {
      e.detail.parameters.upload_tokens = upload.pending.map(function (entry) { return entry.token; });
    }
  });
  document.addEventListener('htmx:beforeRequest', function (e) {
    var detail = e.detail;
    if (initiatingRequest(detail)) return;
    if (upload && (detail.target.id === 'admin-modal-content' || detail.target === upload.gallery)) e.preventDefault();
  });
  document.addEventListener('htmx:beforeSend', function (e) {
    if (!initiatingRequest(e.detail)) {
      if (e.detail.target.id === 'productImagesList') galleryRequests.add(e.detail.xhr);
      return;
    }
    upload.xhr = e.detail.xhr;
    var attempt = upload, guide = attempt.guide;
    attempt.input.disabled = true;
    function waiting() { if (upload === attempt) setTransferStatus(guide, 'waiting', 'ارسال کامل شد؛ در انتظار پردازش و پاسخ سرور…'); }
    attempt.xhr.upload.addEventListener('progress', function (event) {
      if (upload !== attempt || guide.querySelector('.imgguide-transfer').dataset.phase === 'waiting') return;
      if (!event.lengthComputable || !event.total) return;
      if (event.loaded >= event.total) waiting();
      else setTransferStatus(guide, 'upload', 'در حال ارسال تصاویر — ' + fa(Math.floor((event.loaded / event.total) * 100)) + '٪', event.loaded / event.total);
    });
    attempt.xhr.upload.addEventListener('load', waiting);
  });
  document.addEventListener('htmx:beforeSwap', function (e) {
    if (!upload || e.detail.xhr !== upload.xhr) return;
    var detail = e.detail, result;
    try { result = JSON.parse(detail.xhr.getResponseHeader('X-Product-Image-Result')); } catch (error) { /* invalid */ }
    if (detail.target !== upload.gallery || !detail.shouldSwap || !result || result.total !== upload.pending.length ||
        !Array.isArray(result.saved) || new Set(result.saved).size !== result.saved.length ||
        !result.saved.every(function (index) { return Number.isInteger(index) && index >= 0 && index < result.total; })) {
      detail.shouldSwap = false;
      return;
    }
    upload.result = result;
  });
  document.addEventListener('htmx:afterRequest', function (e) {
    var detail = e.detail;
    galleryRequests.delete(detail.xhr);
    if (!ownRequest(detail) || !detail.xhr.status) return;
    var gallery = document.getElementById('productImagesList');
    var result = detail.successful && gallery && gallery !== upload.gallery ? upload.result : null;
    upload.finish(result, 'ذخیرهٔ تصاویر تأیید نشد. ارتباط یا پاسخ سرور را بررسی کنید.');
  });
  Object.entries({
    'htmx:sendError': 'ارتباط با سرور قطع شد و ذخیرهٔ تصاویر تأیید نشد.',
    'htmx:sendAbort': 'ارسال متوقف شد و ذخیرهٔ تصاویر تأیید نشد.',
    'htmx:timeout': 'زمان انتظار تمام شد و ذخیرهٔ تصاویر تأیید نشد.',
    'htmx:onLoadError': 'پاسخ سرور خوانده نشد و ذخیرهٔ تصاویر تأیید نشد.'
  }).forEach(function (entry) {
    document.addEventListener(entry[0], function (e) {
      galleryRequests.delete(e.detail.xhr);
      if (ownRequest(e.detail)) upload.finish(null, entry[1]);
    });
  });
  document.addEventListener('submit', function (e) { if (upload && e.target.id === 'productSaveForm') e.preventDefault(); }, true);
  document.addEventListener('click', function (e) {
    if (upload && e.target.closest && e.target.closest('a[href]')) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  window.addEventListener('beforeunload', function (e) { if (upload) { e.preventDefault(); e.returnValue = true; } });

  document.addEventListener('change', function (e) {
    var input = e.target;
    if (!input || input.disabled || input.tagName !== 'INPUT') return;
    if (input.type === 'checkbox' && /^remove_/.test(input.name || '')) {
      var dual = input.closest('[data-rm-dual-uploader]');
      if (dual) reconcileDual(dual);
      return;
    }
    if (input.type !== 'file') return;
    var scope = input.closest('form') || document;
    Array.prototype.forEach.call(scope.querySelectorAll('[data-image-guide]'), function (g) {
      var name = g.getAttribute('data-input-name') || '';
      if (!name || name === input.name) handle(g, input);
    });
  }, true);

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { initExistingGuides(document); });
  } else {
    initExistingGuides(document);
  }
  document.addEventListener('htmx:afterSwap', function (e) {
    initExistingGuides((e && e.detail && e.detail.target) || document);
  });

  window.RastiSiImageGuide = {
    verdict: verdict,
    reconcileDual: reconcileDual,
    initExistingGuides: initExistingGuides,
    enhanceFilePickers: enhanceFilePickers
  };
})();
