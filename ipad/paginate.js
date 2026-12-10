/* NotePress iPad paginator. Runs locally in a browser or Node. No network, no canvas. */
(function (root) {
  "use strict";

  var LETTER_WIDTH = 612;
  var LETTER_HEIGHT = 792;
  var MARGIN = 36;
  var CONTENT_WIDTH = LETTER_WIDTH - MARGIN * 2; // 540
  var CONTENT_HEIGHT = LETTER_HEIGHT - MARGIN * 2; // 720
  var OVERLAP = 12;
  var STEP = CONTENT_HEIGHT - OVERLAP; // 708
  var PAGE_EPSILON = 1e-7;

  var MAX_INPUT_BYTES = 50 * 1024 * 1024;
  var MAX_OUTPUT_BYTES = 256 * 1024 * 1024;
  var MAX_OUTPUT_PAGES = 200;
  var MAX_SOURCE_POINTS = 2000000;
  var MAX_PNG_DIMENSION = 200000;
  var MAX_PNG_PIXELS = 80000000;
  var MAX_PNG_DECODED_BYTES = 320 * 1024 * 1024;
  var MIN_PNG_WIDTH = 1500;

  var PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

  function fail(message) {
    throw new Error(message);
  }

  function normalizeInput(bytes) {
    var data;
    if (bytes instanceof Uint8Array) {
      data = bytes;
    } else if (typeof ArrayBuffer !== "undefined" && bytes instanceof ArrayBuffer) {
      data = new Uint8Array(bytes);
    } else if (ArrayBuffer.isView(bytes)) {
      data = new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    } else {
      fail("Choose a PDF or PNG file first.");
    }
    if (data.byteLength === 0) {
      fail("This file is empty. Choose a Notes export that contains a drawing.");
    }
    if (data.byteLength > MAX_INPUT_BYTES) {
      fail("This file is larger than the 50 MB limit. Choose a smaller PDF or PNG.");
    }
    return data;
  }

  function isPdf(data) {
    return data.length >= 5 &&
      data[0] === 0x25 && data[1] === 0x50 && data[2] === 0x44 &&
      data[3] === 0x46 && data[4] === 0x2d;
  }

  function isPng(data) {
    if (data.length < PNG_SIGNATURE.length) return false;
    for (var i = 0; i < PNG_SIGNATURE.length; i += 1) {
      if (data[i] !== PNG_SIGNATURE[i]) return false;
    }
    return true;
  }

  function outputPageCount(renderedHeight) {
    if (!Number.isFinite(renderedHeight) || renderedHeight <= 0) {
      fail("This page has invalid dimensions.");
    }
    var extra = renderedHeight - CONTENT_HEIGHT;
    if (extra <= PAGE_EPSILON) return 1;
    return 2 + Math.floor((extra - PAGE_EPSILON) / STEP);
  }

  function assertPageLimit(pages, noun) {
    if (pages > MAX_OUTPUT_PAGES) {
      fail("This " + noun + " would need " + pages + " Letter pages. The limit is " +
        MAX_OUTPUT_PAGES + " pages. Choose a smaller export.");
    }
  }

  function clipToPrintableArea(page, PDFLib) {
    page.pushOperators(
      PDFLib.pushGraphicsState(),
      PDFLib.rectangle(MARGIN, MARGIN, CONTENT_WIDTH, CONTENT_HEIGHT),
      PDFLib.clip(),
      PDFLib.endPath()
    );
  }

  function finishClip(page, PDFLib) {
    page.pushOperators(PDFLib.popGraphicsState());
  }

  async function saveOutput(output) {
    var saved;
    try {
      saved = await output.save();
    } catch (error) {
      fail("The paginated PDF could not be created. Try a smaller export.");
    }
    if (saved.length > MAX_OUTPUT_BYTES) {
      fail("The paginated PDF would be larger than the 256 MB limit. Choose a smaller export.");
    }
    return saved instanceof Uint8Array ? saved : new Uint8Array(saved);
  }

  async function paginatePdf(data, PDFLib) {
    var source;
    try {
      source = await PDFLib.PDFDocument.load(data, {
        ignoreEncryption: false,
        updateMetadata: false
      });
    } catch (error) {
      if (/encrypt/i.test(String(error && error.message))) {
        fail("This PDF is encrypted, so it cannot be paginated. Save an unencrypted copy and try again.");
      }
      fail("This PDF could not be read. It may be damaged or use an unsupported format.");
    }

    if (source.isEncrypted) {
      fail("This PDF is encrypted, so it cannot be paginated. Save an unencrypted copy and try again.");
    }

    var pageCount;
    try {
      pageCount = source.getPageCount();
    } catch (error) {
      fail("This PDF could not be read. It may be damaged or use an unsupported format.");
    }
    if (pageCount === 0) {
      fail("This PDF has no pages. Choose a PDF with one tall page.");
    }
    if (pageCount !== 1) {
      fail("This PDF has " + pageCount + " pages. Choose a single tall page exported from Notes.");
    }

    var page;
    try {
      page = source.getPage(0);
    } catch (error) {
      fail("This PDF page could not be read. It may be damaged or use an unsupported format.");
    }
    var rotation = 0;
    try {
      var rotationObject = page.getRotation();
      rotation = Number(rotationObject && rotationObject.angle) || 0;
    } catch (error) {
      fail("This PDF page has an invalid rotation.");
    }
    rotation = ((rotation % 360) + 360) % 360;
    if (rotation !== 0) {
      fail("This PDF page is rotated. Export it upright and try again.");
    }

    var annotations = null;
    try {
      annotations = page.node.Annots();
    } catch (error) {
      fail("This PDF page has invalid annotations.");
    }
    if (annotations && typeof annotations.size === "function" && annotations.size() > 0) {
      fail("This PDF page has annotations. Remove or flatten them, then export it again.");
    }

    var contentCount = 0;
    try {
      var pageContents = page.node.Contents();
      if (pageContents) {
        contentCount = typeof pageContents.size === "function" ? pageContents.size() : 1;
      }
    } catch (error) {
      fail("This PDF page has invalid content. Export the note again.");
    }
    if (contentCount === 0) {
      // pdf-lib cannot embed a page that has no content stream at all. Add an
      // empty one so a plain blank page still fails or succeeds on its geometry.
      try {
        page.pushOperators();
      } catch (error) {
        fail("This PDF page has invalid content. Export the note again.");
      }
    }

    var media;
    var crop;
    try {
      media = page.getMediaBox();
      crop = page.getCropBox();
    } catch (error) {
      fail("This PDF has an invalid crop box. Export the note again.");
    }
    if (!isFiniteRectangle(media) || !isFiniteRectangle(crop) ||
        media.width <= 0 || media.height <= 0 || crop.width <= 0 || crop.height <= 0) {
      fail("This PDF has an invalid crop box. Export the note again.");
    }
    var tolerance = 0.01;
    if (crop.x < media.x - tolerance ||
        crop.y < media.y - tolerance ||
        crop.x + crop.width > media.x + media.width + tolerance ||
        crop.y + crop.height > media.y + media.height + tolerance) {
      fail("This PDF crop box is outside the page. Export the note again.");
    }
    if (crop.width > MAX_SOURCE_POINTS || crop.height > MAX_SOURCE_POINTS) {
      fail("This PDF page is too large to paginate safely. Export a smaller copy.");
    }

    var scale = CONTENT_WIDTH / crop.width;
    var renderedHeight = crop.height * scale;
    var pages = outputPageCount(renderedHeight);
    if (pages === 1) {
      fail("This PDF already fits on one US Letter page. Choose a taller export.");
    }
    assertPageLimit(pages, "PDF");

    // Embed the cropped source page once. Each output page references the same
    // form XObject and clips the full image at a different vertical offset.
    var output;
    var embedded;
    try {
      output = await PDFLib.PDFDocument.create();
      embedded = await output.embedPage(page, {
        left: crop.x,
        right: crop.x + crop.width,
        bottom: crop.y,
        top: crop.y + crop.height
      });
    } catch (error) {
      fail("The PDF page could not be embedded. Try exporting a simpler single-page PDF.");
    }

    for (var index = 0; index < pages; index += 1) {
      var outputPage = output.addPage([LETTER_WIDTH, LETTER_HEIGHT]);
      clipToPrintableArea(outputPage, PDFLib);
      outputPage.drawPage(embedded, {
        x: MARGIN,
        y: MARGIN + CONTENT_HEIGHT + index * STEP - renderedHeight,
        width: CONTENT_WIDTH,
        height: renderedHeight
      });
      finishClip(outputPage, PDFLib);
    }

    return { bytes: await saveOutput(output), pages: pages, kind: "pdf" };
  }

  function isFiniteRectangle(rectangle) {
    return !!rectangle &&
      Number.isFinite(rectangle.x) &&
      Number.isFinite(rectangle.y) &&
      Number.isFinite(rectangle.width) &&
      Number.isFinite(rectangle.height);
  }

  async function paginatePng(data, PDFLib) {
    var png = parsePng(data);
    if (png.width < MIN_PNG_WIDTH) {
      fail("This PNG is only " + png.width + " pixels wide. Use an export at least " +
        MIN_PNG_WIDTH + " pixels wide so the handwriting stays sharp.");
    }
    if (png.width > MAX_PNG_DIMENSION || png.height > MAX_PNG_DIMENSION) {
      fail("This PNG has dimensions that are too large to paginate safely.");
    }
    var pixels = png.width * png.height;
    if (!Number.isSafeInteger(pixels) || pixels > MAX_PNG_PIXELS) {
      fail("This PNG is larger than the 80 megapixel limit. Export a smaller copy.");
    }
    if (png.expectedBytes > MAX_PNG_DECODED_BYTES) {
      fail("This PNG would need too much memory to inspect. Export a smaller copy.");
    }

    var scale = CONTENT_WIDTH / png.width;
    var renderedHeight = png.height * scale;
    var pages = outputPageCount(renderedHeight);
    if (pages === 1) {
      fail("This PNG already fits on one US Letter page. Choose a taller export.");
    }
    assertPageLimit(pages, "PNG");

    var evidence = await scanPngTransparency(png);
    if (evidence.fraction < 0.10 || evidence.interiorFraction < 0.05 ||
        evidence.corners.some(function (count) { return count === 0; })) {
      fail("This PNG does not appear to have a transparent paper background. " +
        "Use a transparent Notes export, not a screenshot or white-background image.");
    }

    // Embed the original PNG once, alpha included. Pages reveal slices with a
    // clip rectangle instead of generating resampled tiles.
    var output;
    var image;
    try {
      output = await PDFLib.PDFDocument.create();
      image = await output.embedPng(data);
    } catch (error) {
      fail("This PNG could not be embedded. It may use an unsupported PNG format.");
    }

    for (var index = 0; index < pages; index += 1) {
      var outputPage = output.addPage([LETTER_WIDTH, LETTER_HEIGHT]);
      clipToPrintableArea(outputPage, PDFLib);
      outputPage.drawImage(image, {
        x: MARGIN,
        y: MARGIN + CONTENT_HEIGHT + index * STEP - renderedHeight,
        width: CONTENT_WIDTH,
        height: renderedHeight
      });
      finishClip(outputPage, PDFLib);
    }

    return { bytes: await saveOutput(output), pages: pages, kind: "png" };
  }

  async function paginate(bytes, PDFLib) {
    var data = normalizeInput(bytes);
    if (!PDFLib || !PDFLib.PDFDocument || typeof PDFLib.PDFDocument.load !== "function") {
      fail("The local PDF engine is unavailable. Reload the page and try again.");
    }
    if (isPng(data)) {
      return paginatePng(data, PDFLib);
    }
    if (isPdf(data)) {
      return paginatePdf(data, PDFLib);
    }
    fail("Unsupported file. Choose a PDF or a transparent PNG exported from Notes.");
  }

  // ---- PNG parsing and transparency inspection ---------------------------------

  var crcTable = null;

  function getCrcTable() {
    if (crcTable) return crcTable;
    var table = new Uint32Array(256);
    for (var n = 0; n < 256; n += 1) {
      var value = n;
      for (var k = 0; k < 8; k += 1) {
        value = (value & 1) ? (0xedb88320 ^ (value >>> 1)) : (value >>> 1);
      }
      table[n] = value >>> 0;
    }
    crcTable = table;
    return table;
  }

  function crc32(bytes, start, end) {
    var table = getCrcTable();
    var value = 0xffffffff;
    for (var index = start; index < end; index += 1) {
      value = table[(value ^ bytes[index]) & 0xff] ^ (value >>> 8);
    }
    return (value ^ 0xffffffff) >>> 0;
  }

  function readUint32(bytes, offset) {
    return ((bytes[offset] * 0x1000000) +
      (bytes[offset + 1] << 16) +
      (bytes[offset + 2] << 8) +
      bytes[offset + 3]) >>> 0;
  }

  function chunkType(bytes, offset) {
    return String.fromCharCode(bytes[offset], bytes[offset + 1], bytes[offset + 2], bytes[offset + 3]);
  }

  function channelsForColorType(colorType) {
    switch (colorType) {
      case 0: return 1;
      case 2: return 3;
      case 3: return 1;
      case 4: return 2;
      case 6: return 4;
      default: return 0;
    }
  }

  function validBitDepth(colorType, bitDepth) {
    if (colorType === 0) return bitDepth === 1 || bitDepth === 2 || bitDepth === 4 || bitDepth === 8 || bitDepth === 16;
    if (colorType === 2) return bitDepth === 8 || bitDepth === 16;
    if (colorType === 3) return bitDepth === 1 || bitDepth === 2 || bitDepth === 4 || bitDepth === 8;
    if (colorType === 4 || colorType === 6) return bitDepth === 8 || bitDepth === 16;
    return false;
  }

  function parsePng(bytes) {
    if (!isPng(bytes)) {
      fail("This file is not a valid PNG.");
    }
    var offset = PNG_SIGNATURE.length;
    var header = null;
    var paletteEntries = 0;
    var transparency = null;
    var idatChunks = [];
    var idatLength = 0;
    var sawEnd = false;
    var firstChunk = true;

    while (offset < bytes.length) {
      if (offset + 12 > bytes.length) {
        fail("This PNG is truncated or damaged.");
      }
      var length = readUint32(bytes, offset);
      var typeStart = offset + 4;
      var dataStart = offset + 8;
      var dataEnd = dataStart + length;
      if (!Number.isSafeInteger(dataEnd) || dataEnd + 4 > bytes.length) {
        fail("This PNG is truncated or damaged.");
      }
      var type = chunkType(bytes, typeStart);
      if (crc32(bytes, typeStart, dataEnd) !== readUint32(bytes, dataEnd)) {
        fail("This PNG is damaged (checksum mismatch).");
      }
      if (firstChunk && type !== "IHDR") {
        fail("This PNG is missing its header.");
      }
      firstChunk = false;

      if (type === "IHDR") {
        if (header || length !== 13) {
          fail("This PNG has an invalid header.");
        }
        var width = readUint32(bytes, dataStart);
        var height = readUint32(bytes, dataStart + 4);
        var bitDepth = bytes[dataStart + 8];
        var colorType = bytes[dataStart + 9];
        var compression = bytes[dataStart + 10];
        var filterMethod = bytes[dataStart + 11];
        var interlace = bytes[dataStart + 12];
        if (width === 0 || height === 0) {
          fail("This PNG has invalid dimensions.");
        }
        if (!validBitDepth(colorType, bitDepth)) {
          fail("This PNG uses an unsupported color format.");
        }
        if (compression !== 0 || filterMethod !== 0) {
          fail("This PNG uses an unsupported compression or filter method.");
        }
        if (interlace !== 0) {
          fail("Interlaced PNGs are not supported. Export a standard PNG and try again.");
        }
        var channels = channelsForColorType(colorType);
        var rowBytes = Math.ceil(width * channels * bitDepth / 8);
        header = {
          width: width,
          height: height,
          bitDepth: bitDepth,
          colorType: colorType,
          channels: channels,
          rowBytes: rowBytes,
          scanSize: rowBytes + 1,
          expectedBytes: (rowBytes + 1) * height
        };
      } else if (type === "PLTE") {
        if (length === 0 || length % 3 !== 0 || length > 768) {
          fail("This PNG has an invalid palette.");
        }
        paletteEntries = length / 3;
      } else if (type === "tRNS") {
        if (transparency) {
          fail("This PNG has duplicate transparency data.");
        }
        transparency = bytes.subarray(dataStart, dataEnd);
      } else if (type === "IDAT") {
        if (length === 0) {
          fail("This PNG has an empty image data chunk.");
        }
        idatChunks.push(bytes.subarray(dataStart, dataEnd));
        idatLength += length;
      } else if (type === "IEND") {
        if (length !== 0) {
          fail("This PNG has an invalid ending chunk.");
        }
        sawEnd = true;
        break;
      }
      offset = dataEnd + 4;
    }

    if (!header || !sawEnd || idatChunks.length === 0) {
      fail("This PNG is incomplete or damaged.");
    }
    if (!Number.isSafeInteger(header.expectedBytes)) {
      fail("This PNG dimensions are too large to inspect.");
    }
    if (header.colorType === 3 && paletteEntries === 0) {
      fail("This PNG is missing its color palette.");
    }

    var alpha = null;
    if (transparency) {
      if (header.colorType === 0) {
        if (transparency.length !== 2) fail("This PNG has invalid transparency data.");
        alpha = { type: "gray", key: (transparency[0] << 8) | transparency[1] };
      } else if (header.colorType === 2) {
        if (transparency.length !== 6) fail("This PNG has invalid transparency data.");
        alpha = {
          type: "rgb",
          key: [
            (transparency[0] << 8) | transparency[1],
            (transparency[2] << 8) | transparency[3],
            (transparency[4] << 8) | transparency[5]
          ]
        };
      } else if (header.colorType === 3) {
        if (transparency.length > paletteEntries) {
          fail("This PNG has invalid palette transparency data.");
        }
        alpha = { type: "palette", table: transparency };
      } else {
        fail("This PNG has invalid transparency data.");
      }
    }

    if (header.colorType !== 4 && header.colorType !== 6 && !alpha) {
      fail("This PNG has no transparency. Use a transparent PNG export, not a screenshot.");
    }

    var idat = new Uint8Array(idatLength);
    var cursor = 0;
    for (var index = 0; index < idatChunks.length; index += 1) {
      idat.set(idatChunks[index], cursor);
      cursor += idatChunks[index].length;
    }

    return {
      width: header.width,
      height: header.height,
      bitDepth: header.bitDepth,
      colorType: header.colorType,
      channels: header.channels,
      rowBytes: header.rowBytes,
      scanSize: header.scanSize,
      expectedBytes: header.expectedBytes,
      alpha: alpha,
      idat: idat
    };
  }

  function samplePacked(row, x, bitDepth) {
    if (bitDepth === 8) return row[x];
    if (bitDepth === 16) return (row[x * 2] << 8) | row[x * 2 + 1];
    var bit = x * bitDepth;
    var shift = 8 - bitDepth - (bit & 7);
    return (row[bit >> 3] >> shift) & ((1 << bitDepth) - 1);
  }

  function isTransparentPixel(png, row, x) {
    var alpha = png.alpha;
    if (png.colorType === 6) {
      if (png.bitDepth === 8) return row[x * 4 + 3] === 0;
      return row[x * 8 + 6] === 0 && row[x * 8 + 7] === 0;
    }
    if (png.colorType === 4) {
      if (png.bitDepth === 8) return row[x * 2 + 1] === 0;
      return row[x * 4 + 2] === 0 && row[x * 4 + 3] === 0;
    }
    if (png.colorType === 3) {
      var paletteIndex = samplePacked(row, x, png.bitDepth);
      return paletteIndex < alpha.table.length && alpha.table[paletteIndex] === 0;
    }
    if (png.colorType === 0) {
      return samplePacked(row, x, png.bitDepth) === alpha.key;
    }
    if (png.colorType === 2) {
      if (png.bitDepth === 8) {
        return row[x * 3] === alpha.key[0] &&
          row[x * 3 + 1] === alpha.key[1] &&
          row[x * 3 + 2] === alpha.key[2];
      }
      var offset = x * 6;
      return ((row[offset] << 8) | row[offset + 1]) === alpha.key[0] &&
        ((row[offset + 2] << 8) | row[offset + 3]) === alpha.key[1] &&
        ((row[offset + 4] << 8) | row[offset + 5]) === alpha.key[2];
    }
    return false;
  }

  function unfilterRow(row, previous, bytesPerPixel, filter) {
    var index;
    switch (filter) {
      case 0:
        return;
      case 1:
        for (index = bytesPerPixel; index < row.length; index += 1) {
          row[index] = (row[index] + row[index - bytesPerPixel]) & 0xff;
        }
        return;
      case 2:
        for (index = 0; index < row.length; index += 1) {
          row[index] = (row[index] + previous[index]) & 0xff;
        }
        return;
      case 3:
        for (index = 0; index < row.length; index += 1) {
          var left = index >= bytesPerPixel ? row[index - bytesPerPixel] : 0;
          row[index] = (row[index] + ((left + previous[index]) >> 1)) & 0xff;
        }
        return;
      case 4:
        for (index = 0; index < row.length; index += 1) {
          var a = index >= bytesPerPixel ? row[index - bytesPerPixel] : 0;
          var b = previous[index];
          var c = index >= bytesPerPixel ? previous[index - bytesPerPixel] : 0;
          var estimate = a + b - c;
          var distanceA = Math.abs(estimate - a);
          var distanceB = Math.abs(estimate - b);
          var distanceC = Math.abs(estimate - c);
          var predictor = distanceA <= distanceB && distanceA <= distanceC ? a :
            (distanceB <= distanceC ? b : c);
          row[index] = (row[index] + predictor) & 0xff;
        }
        return;
      default:
        fail("This PNG uses an unsupported row filter.");
    }
  }

  function makeTransparencyScanner(png) {
    var width = png.width;
    var height = png.height;
    var rowBytes = png.rowBytes;
    var bytesPerPixel = Math.max(1, Math.ceil(png.channels * png.bitDepth / 8));
    var stepX = Math.max(1, Math.floor(width / 400));
    var stepY = Math.max(1, Math.floor(height / 400));
    var cornerWidth = Math.max(1, Math.floor(width * 0.05));
    var cornerHeight = Math.max(1, Math.floor(height * 0.05));
    var cornerX = [0, Math.floor((cornerWidth - 1) / 3), Math.floor((cornerWidth - 1) * 2 / 3), cornerWidth - 1];
    var row = new Uint8Array(rowBytes);
    var previous = new Uint8Array(rowBytes);
    var carry = new Uint8Array(0);
    var y = 0;
    var sampled = 0;
    var transparent = 0;
    var interiorSampled = 0;
    var interiorTransparent = 0;
    var corners = [0, 0, 0, 0];
    var interiorLeft = width * 0.10;
    var interiorRight = width * 0.90;
    var interiorTop = height * 0.10;
    var interiorBottom = height * 0.90;

    function sampleCorner(tile, base, rowData) {
      for (var index = 0; index < cornerX.length; index += 1) {
        var x = base + cornerX[index];
        if (x >= 0 && x < width && isTransparentPixel(png, rowData, x)) {
          corners[tile] += 1;
        }
      }
    }

    function sample(rowData, scanY) {
      if (scanY % stepY === 0) {
        for (var x = 0; x < width; x += stepX) {
          var clear = isTransparentPixel(png, rowData, x);
          sampled += 1;
          if (clear) transparent += 1;
          if (x >= interiorLeft && x < interiorRight && scanY >= interiorTop && scanY < interiorBottom) {
            interiorSampled += 1;
            if (clear) interiorTransparent += 1;
          }
        }
      }
      if (scanY < cornerHeight) {
        sampleCorner(0, 0, rowData);
        sampleCorner(1, width - cornerWidth, rowData);
      } else if (scanY >= height - cornerHeight) {
        sampleCorner(2, 0, rowData);
        sampleCorner(3, width - cornerWidth, rowData);
      }
    }

    function processRow(source, start) {
      if (y >= height) {
        fail("This PNG contains more image data than its header declares.");
      }
      var filter = source[start];
      if (filter > 4) {
        fail("This PNG uses an invalid row filter.");
      }
      row.set(source.subarray(start + 1, start + 1 + rowBytes));
      unfilterRow(row, previous, bytesPerPixel, filter);
      sample(row, y);
      y += 1;
      var oldPrevious = previous;
      previous = row;
      row = oldPrevious;
    }

    function feed(chunk) {
      var buffer;
      if (carry.length > 0) {
        buffer = new Uint8Array(carry.length + chunk.length);
        buffer.set(carry, 0);
        buffer.set(chunk, carry.length);
      } else {
        buffer = chunk;
      }
      var start = 0;
      while (buffer.length - start >= png.scanSize) {
        processRow(buffer, start);
        start += png.scanSize;
      }
      carry = start < buffer.length ? buffer.slice(start) : new Uint8Array(0);
    }

    function finish() {
      if (y !== height || carry.length !== 0) {
        fail("This PNG is missing image data or is damaged.");
      }
      return {
        fraction: sampled === 0 ? 0 : transparent / sampled,
        interiorFraction: interiorSampled === 0 ? 0 : interiorTransparent / interiorSampled,
        corners: corners
      };
    }

    return { feed: feed, finish: finish };
  }

  async function scanPngTransparency(png) {
    var scanner = makeTransparencyScanner(png);
    var total = 0;
    await inflatePng(png.idat, png.expectedBytes, function (chunk) {
      total += chunk.length;
      if (total > png.expectedBytes) {
        fail("This PNG contains more image data than its header declares.");
      }
      scanner.feed(chunk);
    });
    if (total !== png.expectedBytes) {
      fail("This PNG is missing image data or is damaged.");
    }
    return scanner.finish();
  }

  async function inflatePng(idat, expected, onData) {
    if (typeof DecompressionStream === "function" && typeof Blob === "function") {
      var stream;
      try {
        stream = new Blob([idat]).stream().pipeThrough(new DecompressionStream("deflate"));
      } catch (error) {
        fail("This PNG could not be decompressed. Export it again.");
      }
      var reader = stream.getReader();
      var total = 0;
      try {
        while (true) {
          var result = await reader.read();
          if (result.done) break;
          total += result.value.length;
          if (total > expected) {
            fail("This PNG contains more image data than its header declares.");
          }
          onData(result.value);
        }
      } catch (error) {
        if (error && error.message && /^This PNG/.test(error.message)) throw error;
        fail("This PNG could not be decompressed. It may be damaged.");
      } finally {
        if (reader.releaseLock) {
          try { reader.releaseLock(); } catch (error) { /* already released */ }
        }
      }
      return;
    }

    if (typeof require === "function") {
      var zlib = null;
      try {
        zlib = require("zlib");
      } catch (error) {
        zlib = null;
      }
      if (!zlib || typeof zlib.createInflate !== "function") {
        fail("This browser cannot inspect PNG transparency. Try a PDF export instead.");
      }
      await new Promise(function (resolve, reject) {
        var inflater = zlib.createInflate();
        var total = 0;
        var settled = false;
        function stop(error) {
          if (settled) return;
          settled = true;
          try { inflater.destroy(); } catch (ignored) { /* already closed */ }
          reject(error);
        }
        inflater.on("data", function (chunk) {
          if (settled) return;
          total += chunk.length;
          if (total > expected) {
            stop(new Error("This PNG contains more image data than its header declares."));
            return;
          }
          try {
            onData(chunk);
          } catch (error) {
            stop(error);
          }
        });
        inflater.on("error", function () {
          stop(new Error("This PNG could not be decompressed. It may be damaged."));
        });
        inflater.on("end", function () {
          if (!settled) {
            settled = true;
            resolve();
          }
        });
        inflater.end(idat);
      });
      return;
    }

    fail("This browser cannot inspect PNG transparency. Try a PDF export instead.");
  }

  var api = Object.freeze({ paginate: paginate });
  root.NotePressPaginate = api;
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : (typeof self !== "undefined" ? self : this));
