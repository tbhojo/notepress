"use strict";

const assert = require("node:assert/strict");
const zlib = require("node:zlib");
const path = require("node:path");
const PDFLib = require(path.join(__dirname, "..", "ipad", "vendor", "pdf-lib.min.js"));
const { paginate } = require(path.join(__dirname, "..", "ipad", "paginate.js"));

const LETTER = [612, 792];
const MAX_INPUT_BYTES = 50 * 1024 * 1024;
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

const tests = [];
function test(name, fn) {
  tests.push({ name, fn });
}

function crcTable() {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let value = n;
    for (let k = 0; k < 8; k += 1) {
      value = (value & 1) ? (0xedb88320 ^ (value >>> 1)) : (value >>> 1);
    }
    table[n] = value >>> 0;
  }
  return table;
}
const CRC_TABLE = crcTable();

function crc32(buffer) {
  let value = 0xffffffff;
  for (const byte of buffer) {
    value = CRC_TABLE[(value ^ byte) & 0xff] ^ (value >>> 8);
  }
  return (value ^ 0xffffffff) >>> 0;
}

function pngChunk(type, data) {
  const typeBuffer = Buffer.from(type, "ascii");
  const body = Buffer.concat([typeBuffer, data]);
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const checksum = Buffer.alloc(4);
  checksum.writeUInt32BE(crc32(body), 0);
  return Buffer.concat([length, body, checksum]);
}

function paeth(left, above, upperLeft) {
  const estimate = left + above - upperLeft;
  const distanceLeft = Math.abs(estimate - left);
  const distanceAbove = Math.abs(estimate - above);
  const distanceUpperLeft = Math.abs(estimate - upperLeft);
  if (distanceLeft <= distanceAbove && distanceLeft <= distanceUpperLeft) return left;
  return distanceAbove <= distanceUpperLeft ? above : upperLeft;
}

function encodePng({ width, height, colorType = 6, pixels, interlace = 0, filterType = 0 }) {
  const channels = colorType === 6 ? 4 : colorType === 2 ? 3 : 1;
  const rowBytes = width * channels;
  const raw = Buffer.alloc((rowBytes + 1) * height);
  for (let y = 0; y < height; y += 1) {
    const rowStart = y * (rowBytes + 1);
    raw[rowStart] = filterType;
    for (let x = 0; x < rowBytes; x += 1) {
      const current = pixels[y * rowBytes + x];
      const left = x >= channels ? pixels[y * rowBytes + x - channels] : 0;
      const above = y > 0 ? pixels[(y - 1) * rowBytes + x] : 0;
      const upperLeft = y > 0 && x >= channels ? pixels[(y - 1) * rowBytes + x - channels] : 0;
      let predictor = 0;
      if (filterType === 1) predictor = left;
      else if (filterType === 2) predictor = above;
      else if (filterType === 3) predictor = Math.floor((left + above) / 2);
      else if (filterType === 4) predictor = paeth(left, above, upperLeft);
      raw[rowStart + 1 + x] = (current - predictor) & 0xff;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = colorType;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = interlace;
  return Buffer.concat([
    PNG_SIGNATURE,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", zlib.deflateSync(raw)),
    pngChunk("IEND", Buffer.alloc(0))
  ]);
}

function fillRectangle(pixels, width, x, y, boxWidth, boxHeight, rgba) {
  for (let row = y; row < y + boxHeight; row += 1) {
    for (let column = x; column < x + boxWidth; column += 1) {
      const offset = (row * width + column) * 4;
      pixels[offset] = rgba[0];
      pixels[offset + 1] = rgba[1];
      pixels[offset + 2] = rgba[2];
      pixels[offset + 3] = rgba[3];
    }
  }
}

function transparentPng(width, height, filterType = 0) {
  const pixels = Buffer.alloc(width * height * 4);
  // Synthetic handwriting marks: top, middle, and bottom, away from the corners.
  fillRectangle(pixels, width, 240, 90, 420, 70, [20, 20, 20, 255]);
  fillRectangle(pixels, width, 180, Math.floor(height / 2), 600, 50, [10, 80, 160, 255]);
  fillRectangle(pixels, width, 360, height - 120, 420, 80, [180, 20, 30, 255]);
  return encodePng({ width, height, pixels, filterType });
}

function opaquePng(width, height) {
  const pixels = Buffer.alloc(width * height * 4, 255);
  fillRectangle(pixels, width, 240, 90, 420, 70, [20, 20, 20, 255]);
  fillRectangle(pixels, width, 180, Math.floor(height / 2), 600, 50, [10, 80, 160, 255]);
  return encodePng({ width, height, pixels });
}

function whitePaperPng(width, height) {
  const pixels = Buffer.alloc(width * height * 4);
  const border = Math.floor(width * 0.08);
  fillRectangle(pixels, width, border, border, width - border * 2, height - border * 2, [255, 255, 255, 255]);
  fillRectangle(pixels, width, 240, 90, 420, 70, [20, 20, 20, 255]);
  return encodePng({ width, height, pixels });
}

function headerOnlyPng(width, height, bitDepth = 8, colorType = 6) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = bitDepth;
  ihdr[9] = colorType;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;
  return Buffer.concat([
    PNG_SIGNATURE,
    pngChunk("IHDR", ihdr),
    pngChunk("IDAT", zlib.deflateSync(Buffer.from([0]))),
    pngChunk("IEND", Buffer.alloc(0))
  ]);
}

function rgbPng(width, height) {
  const pixels = Buffer.alloc(width * height * 3, 255);
  return encodePng({ width, height, colorType: 2, pixels });
}

async function makePdf(options = {}) {
  const {
    media = [600, 2200],
    crop = null,
    pages = 1,
    rotation = 0,
    annotation = false,
    marks = true,
    extraPages = 0
  } = options;
  const document = await PDFLib.PDFDocument.create();
  const page = document.addPage(media);
  if (crop) page.setCropBox(crop[0], crop[1], crop[2], crop[3]);
  if (rotation) page.setRotation(PDFLib.degrees(rotation));
  if (annotation) {
    const annotationObject = document.context.obj({
      Type: "Annot",
      Subtype: "Text",
      Rect: [20, 20, 40, 40],
      Contents: "synthetic"
    });
    page.node.set(PDFLib.PDFName.of("Annots"), document.context.obj([document.context.register(annotationObject)]));
  }
  if (marks) {
    page.drawRectangle({ x: 120, y: 1800, width: 120, height: 30, color: PDFLib.rgb(1, 0, 0) });
    page.drawRectangle({ x: 220, y: 1360, width: 120, height: 30, color: PDFLib.rgb(0, 0.7, 0) });
    page.drawRectangle({ x: 220, y: 1390, width: 120, height: 30, color: PDFLib.rgb(0, 0, 1) });
    page.drawRectangle({ x: 180, y: 1300, width: 260, height: 30, color: PDFLib.rgb(0.9, 0.5, 0) });
    page.drawRectangle({ x: 280, y: 150, width: 120, height: 30, color: PDFLib.rgb(0.5, 0, 0.5) });
  }
  for (let index = 0; index < pages - 1; index += 1) {
    const extra = document.addPage(media);
    if (crop) extra.setCropBox(crop[0], crop[1], crop[2], crop[3]);
    extra.drawRectangle({ x: 20, y: 20, width: 40, height: 40, color: PDFLib.rgb(0, 0, 0) });
  }
  for (let index = 0; index < extraPages; index += 1) {
    document.addPage([612, 792]);
  }
  return document.save({ useObjectStreams: false });
}

function encryptPdf(bytes) {
  const text = Buffer.from(bytes).toString("latin1");
  const encrypt = " /Encrypt << /Filter /Standard /V 1 /R 2 /O <" +
    "00".repeat(32) + "> /U <" + "00".repeat(32) + "> /P -4 >>";
  const modified = text.replace(/(trailer\s*<<[\s\S]*?)(\n?>>\s*startxref)/, (match, before, after) => before + encrypt + after);
  assert.notEqual(modified.length, text.length, "encrypted test PDF was not modified");
  return Buffer.from(modified, "latin1");
}

function pageContentTexts(document, page) {
  const contents = page.node.Contents();
  const references = contents && contents.asArray ? contents.asArray() : [];
  const output = [];
  for (const reference of references) {
    const stream = reference && typeof reference === "object" && "objectNumber" in reference
      ? document.context.lookup(reference)
      : reference;
    const decoded = PDFLib.decodePDFRawStream(stream).decode();
    output.push(Buffer.from(decoded).toString("latin1"));
  }
  return output.join("\n");
}

async function inspectPdf(bytes) {
  const document = await PDFLib.PDFDocument.load(bytes);
  const pages = document.getPages();
  const forms = [];
  const images = [];
  let pageObjects = 0;
  for (const [, object] of document.context.enumerateIndirectObjects()) {
    if (!object || !object.dict || !object.dict.get) continue;
    const type = object.dict.get(PDFLib.PDFName.of("Type"));
    const subtype = object.dict.get(PDFLib.PDFName.of("Subtype"));
    if (type && type.toString() === "/Page") pageObjects += 1;
    if (type && type.toString() === "/XObject" && subtype) {
      if (subtype.toString() === "/Form") forms.push(object);
      if (subtype.toString() === "/Image") images.push(object);
    }
  }
  return {
    document,
    pages,
    forms,
    images,
    pageObjects,
    sizes: pages.map((page) => page.getSize()),
    contents: pages.map((page) => pageContentTexts(document, page))
  };
}

function arrayNumbers(object) {
  return object.asArray().map((entry) => entry.asNumber());
}

function translations(contentText) {
  const values = [];
  const expression = /1 0 0 1 36 (-?\d+(?:\.\d+)?) cm/g;
  let match;
  while ((match = expression.exec(contentText))) values.push(Number(match[1]));
  return values;
}

function assertLetterPages(inspected, count) {
  assert.equal(inspected.pages.length, count);
  assert.equal(inspected.pageObjects, count);
  for (const size of inspected.sizes) {
    assert.deepEqual(size, { width: LETTER[0], height: LETTER[1] });
  }
}

function assertClippedPage(contentText) {
  assert.match(contentText, /36 36 540 720 re\s+W\s+n/);
  assert.equal((contentText.match(/\bDo\b/g) || []).length, 1);
  assert.doesNotMatch(contentText, /\brg\b/);
  assert.doesNotMatch(contentText, /(^|\s)f(\s|$)/);
}

test("PDF: tall single page becomes Letter pages with one embedded form and clip", async () => {
  const source = await makePdf({ crop: [50, 100, 400, 1800] });
  const result = await paginate(new Uint8Array(source), PDFLib);
  assert.equal(result.kind, "pdf");
  assert.equal(result.pages, 4);
  assert.ok(result.bytes instanceof Uint8Array);
  assert.equal(Buffer.from(result.bytes.subarray(0, 5)).toString("ascii"), "%PDF-");

  const inspected = await inspectPdf(result.bytes);
  assertLetterPages(inspected, 4);
  assert.equal(inspected.forms.length, 1, "source page must be embedded exactly once");
  assert.equal(inspected.images.length, 0);
  inspected.contents.forEach(assertClippedPage);

  const form = inspected.forms[0];
  assert.deepEqual(arrayNumbers(form.dict.get(PDFLib.PDFName.of("BBox"))), [50, 100, 450, 1900]);
  assert.deepEqual(arrayNumbers(form.dict.get(PDFLib.PDFName.of("Matrix"))), [1, 0, 0, 1, -50, -100]);
  const formText = Buffer.from(PDFLib.decodePDFRawStream(form).decode()).toString("latin1");
  assert.match(formText, /1 0 0 1 120 1800 cm/);
  assert.match(formText, /1 0 0 1 220 1390 cm/);
  assert.match(formText, /1 0 0 1 220 1360 cm/);
  assert.match(formText, /1 0 0 1 280 150 cm/);
  assert.match(formText, /\bm\b/);
  assert.match(formText, /\bl\b/);
  assert.match(formText, /(^|\s)f(\s|$)/);

  const offsets = translations(inspected.contents[0]);
  assert.equal(offsets.length, 1);
  assert.equal(offsets[0], 756 - 1800 * (540 / 400));
  const allOffsets = inspected.contents.map((text) => {
    const values = translations(text);
    assert.equal(values.length, 1);
    return values[0];
  });
  for (let index = 1; index < allOffsets.length; index += 1) {
    assert.ok(Math.abs((allOffsets[index] - allOffsets[index - 1]) - 708) < 1e-9,
      "consecutive pages must overlap by exactly 12 points (advance 708)");
  }
});

test("PDF: exact content height yields no trailing blank page", async () => {
  const source = await makePdf({ media: [612, 2400], crop: [36, 0, 540, 2136] });
  const result = await paginate(new Uint8Array(source), PDFLib);
  assert.equal(result.pages, 3);
  const inspected = await inspectPdf(result.bytes);
  assertLetterPages(inspected, 3);
  const offsets = inspected.contents.map((text) => translations(text)[0]);
  assert.equal(offsets[offsets.length - 1], 36);
});

test("PDF: content just beyond a page boundary gets the required page", async () => {
  const source = await makePdf({ media: [612, 2400], crop: [36, 0, 540, 2136.5] });
  const result = await paginate(new Uint8Array(source), PDFLib);
  assert.equal(result.pages, 4);
});

test("PDF: one-page, multipage, rotated, annotated, and crop errors are rejected", async () => {
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ media: [612, 800], crop: [0, 0, 600, 760] })), PDFLib),
    /already fits on one US Letter page/
  );
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ crop: [0, 0, 400, 1800], pages: 2 })), PDFLib),
    /2 pages/
  );
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ crop: [0, 0, 400, 1800], rotation: 90 })), PDFLib),
    /rotated/
  );
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ crop: [0, 0, 400, 1800], annotation: true })), PDFLib),
    /annotations/
  );
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ crop: [0, 0, 0, 1800] })), PDFLib),
    /invalid crop box/
  );
  await assert.rejects(
    paginate(new Uint8Array(await makePdf({ media: [600, 2000], crop: [50, 50, 700, 1800] })), PDFLib),
    /crop box is outside the page/
  );
});

test("PDF: encrypted, corrupt, unsupported, oversized, and too-many-page inputs fail clearly", async () => {
  const plain = await makePdf({ crop: [0, 0, 400, 1800] });
  await assert.rejects(
    paginate(new Uint8Array(encryptPdf(plain)), PDFLib),
    /encrypted/
  );
  await assert.rejects(
    paginate(Buffer.from("%PDF-1.7\nnot an actual document\n"), PDFLib),
    /could not be read/
  );
  await assert.rejects(
    paginate(new Uint8Array([1, 2, 3, 4, 5, 6]), PDFLib),
    /Unsupported file/
  );
  await assert.rejects(
    paginate(new Uint8Array(MAX_INPUT_BYTES + 1), PDFLib),
    /50 MB limit/
  );
  const manyPages = await makePdf({ media: [600, 2000000], crop: [0, 0, 1, 2000000] });
  await assert.rejects(
    paginate(new Uint8Array(manyPages), PDFLib),
    /200 pages/
  );
});

test("PNG: tall transparent RGBA image is embedded once at original size", async () => {
  const png = transparentPng(1500, 2200);
  const result = await paginate(new Uint8Array(png), PDFLib);
  assert.equal(result.kind, "png");
  assert.equal(result.pages, 2);

  const inspected = await inspectPdf(result.bytes);
  assertLetterPages(inspected, 2);
  assert.equal(inspected.forms.length, 0);
  const mainImages = inspected.images.filter((object) => object.dict.get(PDFLib.PDFName.of("SMask")));
  const alphaMasks = inspected.images.filter((object) => object.dict.get(PDFLib.PDFName.of("ColorSpace")) &&
    object.dict.get(PDFLib.PDFName.of("ColorSpace")).toString() === "/DeviceGray");
  assert.equal(mainImages.length, 1, "PNG must be embedded exactly once");
  assert.equal(alphaMasks.length, 1, "PNG alpha must be preserved as one soft mask");
  assert.equal(inspected.images.length, 2, "no extra image tiles may be generated");
  inspected.contents.forEach(assertClippedPage);

  const image = mainImages[0];
  assert.equal(image.dict.get(PDFLib.PDFName.of("Width")).asNumber(), 1500);
  assert.equal(image.dict.get(PDFLib.PDFName.of("Height")).asNumber(), 2200);
  assert.equal(alphaMasks[0].dict.get(PDFLib.PDFName.of("Width")).asNumber(), 1500);
  assert.equal(alphaMasks[0].dict.get(PDFLib.PDFName.of("Height")).asNumber(), 2200);
});

test("PNG: standard Sub, Up, Average, and Paeth row filters decode correctly", async () => {
  for (const filterType of [1, 2, 3, 4]) {
    const result = await paginate(new Uint8Array(transparentPng(1500, 2001, filterType)), PDFLib);
    assert.equal(result.kind, "png", "filter " + filterType + " must be accepted");
    assert.equal(result.pages, 2);
  }
});

test("PNG: opaque, narrow, one-page, no-alpha, and damaged inputs are rejected", async () => {
  await assert.rejects(
    paginate(new Uint8Array(opaquePng(1500, 2200)), PDFLib),
    /transparent paper background/
  );
  await assert.rejects(
    paginate(new Uint8Array(whitePaperPng(1500, 2200)), PDFLib),
    /transparent paper background/
  );
  await assert.rejects(
    paginate(new Uint8Array(transparentPng(1499, 2200)), PDFLib),
    /1500 pixels wide/
  );
  await assert.rejects(
    paginate(new Uint8Array(transparentPng(1500, 1900)), PDFLib),
    /already fits on one US Letter page/
  );
  await assert.rejects(
    paginate(new Uint8Array(rgbPng(1500, 2200)), PDFLib),
    /no transparency/
  );
  await assert.rejects(
    paginate(new Uint8Array(headerOnlyPng(20000, 20000)), PDFLib),
    /80 megapixel limit/
  );
  await assert.rejects(
    paginate(new Uint8Array(headerOnlyPng(1500, 28000, 16, 6)), PDFLib),
    /too much memory/
  );

  const damaged = Buffer.from(transparentPng(1500, 2200));
  const idat = damaged.indexOf(Buffer.from("IDAT", "ascii"));
  assert.ok(idat > 0);
  damaged[idat + 6] ^= 0xff;
  await assert.rejects(
    paginate(new Uint8Array(damaged), PDFLib),
    /checksum mismatch/
  );

  const interlaced = Buffer.from(transparentPng(1500, 2200));
  const ihdr = interlaced.indexOf(Buffer.from("IHDR", "ascii"));
  interlaced[ihdr + 4 + 12] = 1;
  // Recompute the IHDR CRC after changing the interlace byte.
  const crcOffset = ihdr + 4 + 13;
  interlaced.writeUInt32BE(crc32(interlaced.subarray(ihdr, crcOffset)), crcOffset);
  await assert.rejects(
    paginate(new Uint8Array(interlaced), PDFLib),
    /Interlaced PNGs are not supported/
  );
});

async function main() {
  let failed = 0;
  for (const entry of tests) {
    try {
      await entry.fn();
      console.log("ok - " + entry.name);
    } catch (error) {
      failed += 1;
      console.error("not ok - " + entry.name);
      console.error(error && error.stack ? error.stack : error);
    }
  }
  if (failed > 0) {
    console.error(failed + " test(s) failed");
    process.exitCode = 1;
  } else {
    console.log(tests.length + " tests passed");
  }
}

main().catch((error) => {
  console.error(error && error.stack ? error.stack : error);
  process.exitCode = 1;
});
