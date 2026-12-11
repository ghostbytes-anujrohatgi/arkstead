// Arkstead: draws the lyric pictures for a karaoke video (the TV gets them as a video with the song's sound).
// Runs with macOS's own JavaScript for Automation and AppKit text drawing, so nothing extra is installed:
//   osascript -l JavaScript tvframes.js <spec.json>
// spec: {w, h, out: folder, frames: [{file, items: [...]}]}. Each item is one of
//   {t: "text", s: "words", x, y, size, bold, color: [r,g,b,a], align: "center"|"left"|"right", maxw, wipe: 0..1, hi: [r,g,b,a]}
//   {t: "box", x, y, w, h, color, r}       a filled rounded box
//   {t: "qr", x, y, size, rows: ["0101..", ...]}   black squares on a white card
//   {t: "grad", c1, c2, angle}            a linear gradient over the whole picture (angle in degrees, 90 = bottom to top)
//   {t: "glow", c1, c2, cx, cy}           a radial gradient over the whole picture (cx, cy: -1..1 from the middle)
//   {t: "image", path, x, y, w, h, alpha, r}   a picture from a file on this Mac (the album cover)
// spec.clear: leave the background see-through (ffmpeg puts a video or visualizer behind the words).
// y is from the top. Prints the number of pictures written.
ObjC.import("AppKit");
ObjC.import("Foundation");

function run(argv) {
  const spec = JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null)));
  const W = spec.w, H = spec.h;
  const col = c => $.NSColor.colorWithSRGBRedGreenBlueAlpha(c[0], c[1], c[2], c.length > 3 ? c[3] : 1);
  const fonts = {};
  const font = (size, bold) => fonts[size + "/" + !!bold] || (fonts[size + "/" + !!bold] = bold ? $.NSFont.boldSystemFontOfSize(size) : $.NSFont.systemFontOfSizeWeight(size, 0.23));
  const attrs = (size, bold, c) => { const a = $.NSMutableDictionary.alloc.init; a.setObjectForKey(font(size, bold), $.NSFontAttributeName); a.setObjectForKey(col(c), $.NSForegroundColorAttributeName); return a; };
  let n = 0; const images = {};
  for (const fr of spec.frames) {
    const rep = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(null, W, H, 8, 4, true, false, $.NSDeviceRGBColorSpace, 0, 0);
    const ctx = $.NSGraphicsContext.graphicsContextWithBitmapImageRep(rep);
    $.NSGraphicsContext.saveGraphicsState; $.NSGraphicsContext.setCurrentContext(ctx);
    if (!spec.clear) { col(spec.bg || [0.027, 0.031, 0.047, 1]).setFill; $.NSRectFill($.NSMakeRect(0, 0, W, H)); }
    for (const it of fr.items) {
      if (it.t === "grad" || it.t === "glow") {
        const gr = $.NSGradient.alloc.initWithStartingColorEndingColor(col(it.c1), col(it.c2));
        if (it.t === "grad") gr.drawInRectAngle($.NSMakeRect(0, 0, W, H), it.angle || 90);
        else gr.drawInRectRelativeCenterPosition($.NSMakeRect(0, 0, W, H), $.NSMakePoint(it.cx || 0, it.cy || 0));
      } else if (it.t === "image") {
        const im = images[it.path] || (images[it.path] = $.NSImage.alloc.initWithContentsOfFile(it.path));
        if (im && !im.isNil()) {
          const rect = $.NSMakeRect(it.x, H - it.y - it.h, it.w, it.h);
          $.NSGraphicsContext.saveGraphicsState;
          if (it.r) $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius(rect, it.r, it.r).addClip;
          im.drawInRectFromRectOperationFraction(rect, $.NSZeroRect, $.NSCompositingOperationSourceOver, it.alpha == null ? 1 : it.alpha);
          $.NSGraphicsContext.restoreGraphicsState;
        }
      } else if (it.t === "box") {
        col(it.color).setFill;
        $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(it.x, H - it.y - it.h, it.w, it.h), it.r || 0, it.r || 0).fill;
      } else if (it.t === "qr") {
        const m = it.rows.length, pad = it.size * 0.1, cell = (it.size - 2 * pad) / m;
        $.NSColor.whiteColor.setFill;
        $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(it.x, H - it.y - it.size, it.size, it.size), 8, 8).fill;
        $.NSColor.blackColor.setFill;
        for (let r = 0; r < m; r++) for (let c = 0; c < m; c++)
          if (it.rows[r][c] === "1") $.NSRectFill($.NSMakeRect(it.x + pad + c * cell, H - it.y - pad - (r + 1) * cell, cell + 0.4, cell + 0.4));
      } else if (it.t === "text" && it.s) {
        let size = it.size;
        const s = $.NSString.alloc.initWithUTF8String(it.s);
        let a = attrs(size, it.bold, it.color), sz = s.sizeWithAttributes(a);
        const maxw = it.maxw || W - 80;
        if (sz.width > maxw) { size = Math.max(12, Math.floor(size * maxw / sz.width)); a = attrs(size, it.bold, it.color); sz = s.sizeWithAttributes(a); }
        const x = it.align === "left" ? it.x : it.align === "right" ? it.x - sz.width : it.x - sz.width / 2;
        const y = H - it.y - sz.height / 2;
        s.drawAtPointWithAttributes($.NSMakePoint(x, y), a);
        if (it.wipe > 0 && it.hi) {                    // the sung part in the highlight colour, drawn over the top
          $.NSGraphicsContext.saveGraphicsState;
          $.NSRectClip($.NSMakeRect(x, y - 4, sz.width * Math.min(1, it.wipe), sz.height + 8));
          s.drawAtPointWithAttributes($.NSMakePoint(x, y), attrs(size, it.bold, it.hi));
          $.NSGraphicsContext.restoreGraphicsState;
        }
      }
    }
    ctx.flushGraphics; $.NSGraphicsContext.restoreGraphicsState;
    rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $()).writeToFileAtomically(spec.out + "/" + fr.file, true);
    n++;
  }
  return String(n);
}
