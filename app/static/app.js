document.addEventListener("DOMContentLoaded", function () {
  var btn = document.getElementById("menu-btn"), side = document.getElementById("sidebar");
  if (btn && side) btn.addEventListener("click", function () { side.classList.toggle("aberta"); });

  var input = document.getElementById("arquivos"), zona = document.getElementById("zona-upload"),
      info = document.getElementById("selecionados");
  if (!input || !zona) return;
  function mostrar() {
    var n = input.files.length;
    info.textContent = n ? n + " arquivo(s) selecionado(s)" : "";
  }
  input.addEventListener("change", mostrar);
  ["dragenter", "dragover"].forEach(function (ev) {
    zona.addEventListener(ev, function (e) { e.preventDefault(); zona.classList.add("arrastando"); });
  });
  ["dragleave", "drop"].forEach(function (ev) {
    zona.addEventListener(ev, function (e) { e.preventDefault(); zona.classList.remove("arrastando"); });
  });
  zona.addEventListener("drop", function (e) { input.files = e.dataTransfer.files; mostrar(); });
});
