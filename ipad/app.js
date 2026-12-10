(function () {
  "use strict";

  var fileInput = document.getElementById("file");
  var fileSummary = document.getElementById("file-summary");
  var paginateButton = document.getElementById("paginate");
  var clearButton = document.getElementById("clear");
  var status = document.getElementById("status");
  var error = document.getElementById("error");
  var resultPanel = document.getElementById("result");
  var resultTitle = document.getElementById("result-title");
  var resultSummary = document.getElementById("result-summary");
  var downloadLink = document.getElementById("download");
  var shareButton = document.getElementById("share");

  if (!fileInput || !paginateButton || !status || !error || !resultPanel) {
    return;
  }

  var state = {
    generation: 0,
    selected: null,
    busy: false,
    url: null,
    blob: null,
    filename: null
  };

  // Keep in sync with the input cap in paginate.js.
  var MAX_INPUT_BYTES = 50 * 1024 * 1024;

  function tooLargeMessage(size) {
    return "This file is " + formatBytes(size) + ". The limit is " + formatBytes(MAX_INPUT_BYTES) +
      ". Export a smaller or lower-resolution copy and try again.";
  }

  function setStatus(message, tone) {
    status.textContent = message;
    if (tone) {
      status.setAttribute("data-tone", tone);
    } else {
      status.removeAttribute("data-tone");
    }
  }

  function showError(message) {
    error.textContent = message;
    error.hidden = false;
  }

  function clearError() {
    error.textContent = "";
    error.hidden = true;
  }

  function setBusy(busy) {
    state.busy = busy;
    paginateButton.disabled = busy || !state.selected;
    paginateButton.textContent = busy ? "Paginating…" : "Paginate into Letter PDF";
    paginateButton.setAttribute("aria-busy", busy ? "true" : "false");
  }

  function revokeUrl() {
    if (state.url) {
      URL.revokeObjectURL(state.url);
      state.url = null;
    }
  }

  function hideResult() {
    revokeUrl();
    state.blob = null;
    state.filename = null;
    resultPanel.hidden = true;
    resultSummary.textContent = "";
    downloadLink.hidden = true;
    downloadLink.removeAttribute("href");
    downloadLink.removeAttribute("download");
    shareButton.hidden = true;
  }

  function isSupported(file) {
    var name = String(file.name || "").toLowerCase();
    var type = String(file.type || "").toLowerCase();
    return type === "application/pdf" || type === "image/png" ||
      /\.pdf$/.test(name) || /\.png$/.test(name);
  }

  function formatBytes(size) {
    if (!isFinite(size) || size < 0) {
      return "";
    }
    if (size < 1024) {
      return size + " B";
    }
    if (size < 1024 * 1024) {
      return (size / 1024).toFixed(size < 10 * 1024 ? 1 : 0) + " KB";
    }
    return (size / (1024 * 1024)).toFixed(size < 10 * 1024 * 1024 ? 1 : 0) + " MB";
  }

  function describeFile(file) {
    var size = formatBytes(file.size);
    return size ? file.name + " — " + size : file.name;
  }

  function makeFilename(originalName) {
    var base = String(originalName || "").replace(/\.(pdf|png)$/i, "");
    base = base.replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, " ");
    base = base.replace(/\s+/g, " ").trim().replace(/^\.+/, "");
    base = base.slice(0, 100).replace(/[. ]+$/, "");
    if (!base) {
      base = "Notes export";
    }
    return base + "-paginated.pdf";
  }

  function normalizeResult(result) {
    if (!result || typeof result !== "object") {
      throw new Error("The paginator returned no output. Try another export.");
    }

    var bytes = result.bytes;
    if (bytes instanceof ArrayBuffer) {
      bytes = new Uint8Array(bytes);
    } else if (ArrayBuffer.isView(bytes)) {
      bytes = new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    }
    if (!bytes || !bytes.byteLength) {
      throw new Error("The paginator returned an empty PDF. Try another export.");
    }

    var pages = Number(result.pages);
    if (!isFinite(pages) || pages < 1 || Math.floor(pages) !== pages) {
      throw new Error("The paginator did not report a valid page count.");
    }

    return {
      bytes: bytes,
      pages: pages,
      kind: typeof result.kind === "string" ? result.kind : ""
    };
  }

  function kindLabel(kind) {
    var value = String(kind || "").toLowerCase();
    if (value.indexOf("png") !== -1 || value.indexOf("image") !== -1 || value.indexOf("raster") !== -1) {
      return "Image-based PDF";
    }
    return "Paginated PDF";
  }

  function friendlyError(err) {
    if (err && typeof err.message === "string") {
      var message = err.message.replace(/\s+/g, " ").trim();
      if (message && message.length <= 300) {
        return message;
      }
    }
    return "This file could not be paginated. It may be encrypted, damaged, or not a single tall page. Export the note again and retry.";
  }

  function makeShareFile() {
    if (!state.blob || !state.filename || typeof File !== "function") {
      return null;
    }
    try {
      return new File([state.blob], state.filename, { type: "application/pdf" });
    } catch (err) {
      return null;
    }
  }

  function configureShare() {
    shareButton.hidden = true;
    if (!navigator.share || !navigator.canShare) {
      return;
    }
    var shareFile = makeShareFile();
    if (!shareFile) {
      return;
    }
    try {
      if (navigator.canShare({ files: [shareFile] })) {
        shareButton.hidden = false;
      }
    } catch (err) {
      shareButton.hidden = true;
    }
  }

  function resetSelection() {
    state.generation += 1;
    state.selected = null;
    fileInput.value = "";
    fileSummary.textContent = "No file chosen";
    hideResult();
    setBusy(false);
  }

  function handleFileChange() {
    state.generation += 1;
    state.selected = null;
    hideResult();
    clearError();

    var file = fileInput.files && fileInput.files[0];
    if (!file) {
      fileSummary.textContent = "No file chosen";
      setBusy(false);
      setStatus("Choose a PDF or PNG export to begin.");
      return;
    }

    if (!isSupported(file)) {
      fileInput.value = "";
      fileSummary.textContent = "No file chosen";
      setBusy(false);
      setStatus("Unsupported file type.", "error");
      showError("Choose a PDF or PNG export. Other file types cannot be paginated here.");
      return;
    }

    if (file.size > MAX_INPUT_BYTES) {
      fileInput.value = "";
      fileSummary.textContent = "No file chosen";
      setBusy(false);
      setStatus("This file is too large.", "error");
      showError(tooLargeMessage(file.size));
      return;
    }

    state.selected = file;
    fileSummary.textContent = describeFile(file);
    setBusy(false);
    setStatus("Ready to paginate " + file.name + ".");
  }

  async function paginateSelectedFile() {
    if (!state.selected || state.busy) {
      return;
    }

    var generation = state.generation + 1;
    state.generation = generation;
    var file = state.selected;

    if (file.size > MAX_INPUT_BYTES) {
      hideResult();
      clearError();
      setStatus("This file is too large.", "error");
      showError(tooLargeMessage(file.size));
      return;
    }

    hideResult();
    clearError();
    setBusy(true);
    setStatus("Reading the file…");

    try {
      if (!window.NotePressPaginate || typeof window.NotePressPaginate.paginate !== "function") {
        throw new Error("The pagination script did not load. Reload the page and try again.");
      }
      if (!window.PDFLib) {
        throw new Error("The PDF library did not load. Reload the page and try again.");
      }

      var buffer = await file.arrayBuffer();
      if (generation !== state.generation) {
        return;
      }

      setStatus("Paginating. Long notes can take a moment; keep this page open.");
      var result = await window.NotePressPaginate.paginate(new Uint8Array(buffer), window.PDFLib);
      if (generation !== state.generation) {
        return;
      }

      var normalized = normalizeResult(result);
      var blob = new Blob([normalized.bytes], { type: "application/pdf" });
      if (generation !== state.generation) {
        return;
      }

      state.blob = blob;
      state.filename = makeFilename(file.name);
      state.url = URL.createObjectURL(blob);

      downloadLink.href = state.url;
      downloadLink.download = state.filename;
      downloadLink.hidden = false;

      var pageWord = normalized.pages === 1 ? "page" : "pages";
      var size = formatBytes(blob.size);
      resultSummary.textContent = normalized.pages + " " + pageWord + " · " +
        kindLabel(normalized.kind) + (size ? " · " + size : "");
      resultPanel.hidden = false;
      configureShare();

      setStatus("Done. " + normalized.pages + " " + pageWord + " ready to save.", "success");
      resultTitle.focus();
    } catch (err) {
      if (generation !== state.generation) {
        return;
      }
      hideResult();
      setStatus("Could not paginate this file.", "error");
      showError(friendlyError(err));
    } finally {
      if (generation === state.generation) {
        setBusy(false);
      }
    }
  }

  async function shareResult() {
    if (!state.blob) {
      return;
    }
    var shareFile = makeShareFile();
    if (!shareFile) {
      showError("Sharing is unavailable here. Use Download PDF instead.");
      return;
    }
    if (!navigator.share || !navigator.canShare) {
      showError("Sharing is unavailable here. Use Download PDF instead.");
      return;
    }

    try {
      await navigator.share({
        files: [shareFile],
        title: "Paginated notes",
        text: "Paginated locally with NotePress."
      });
    } catch (err) {
      if (err && err.name === "AbortError") {
        return;
      }
      showError("Sharing did not complete. Use Download PDF and choose On My iPad.");
    }
  }

  fileInput.addEventListener("change", handleFileChange);

  paginateButton.addEventListener("click", function () {
    paginateSelectedFile();
  });

  clearButton.addEventListener("click", function () {
    resetSelection();
    clearError();
    setStatus("Cleared. Choose a PDF or PNG export to begin.");
    fileInput.focus();
  });

  downloadLink.addEventListener("click", function () {
    if (!state.url) {
      return;
    }
    setStatus("Saving the PDF. Choose On My iPad in the Files dialog.", "success");
  });

  shareButton.addEventListener("click", function () {
    shareResult();
  });

  setBusy(false);
})();
