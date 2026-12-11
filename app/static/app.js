/* Otto — interações (sem framework; compatível com CSP script-src 'self').
 *
 * - Navegação interna: links e formulários trocam só o conteúdo (#app-main), sem recarregar
 *   o sistema. Se algo falhar, cai para a navegação normal do navegador.
 * - Envio de arquivos com barra de progresso real (upload) e indicador de processamento.
 * - Menu lateral recolhível (preferência salva) e gaveta no celular.
 * - Abas, áreas de arrastar e soltar, tooltips dos gráficos e estado de carregamento dos botões.
 */
(function () {
  "use strict";
  var raizHtml = document.documentElement;
  var carregando = null;

  /* ------------------------------------------------------------ menu */
  try { if (localStorage.getItem("menu-recolhido") === "1") raizHtml.classList.add("menu-recolhido"); } catch (e) {}

  /* Celular (≤767): gaveta. Tablet (768–1023): trilho que expande por cima. Computador (≥1024): recolhe para o trilho. */
  var mqCelular = window.matchMedia("(max-width: 767px)");
  var mqTablet = window.matchMedia("(min-width: 768px) and (max-width: 1023px)");

  function alternarMenu() {
    if (mqTablet.matches) { raizHtml.classList.toggle("menu-expandido"); return; }
    var recolhido = raizHtml.classList.toggle("menu-recolhido");
    try { localStorage.setItem("menu-recolhido", recolhido ? "1" : "0"); } catch (e) {}
  }
  function abrirGaveta() {
    raizHtml.classList.add("menu-aberto");
    var b = document.getElementById("menu-btn"); if (b) b.setAttribute("aria-expanded", "true");
    var f = document.getElementById("fechar-menu"); if (f) f.focus({ preventScroll: true });
  }
  function fecharGaveta() {
    var estavaAberta = raizHtml.classList.contains("menu-aberto");
    raizHtml.classList.remove("menu-aberto", "menu-expandido");
    var b = document.getElementById("menu-btn");
    if (b) { b.setAttribute("aria-expanded", "false"); if (estavaAberta && mqCelular.matches) b.focus({ preventScroll: true }); }
  }
  /* ao trocar de faixa de tamanho (girar o tablet, redimensionar), nada fica aberto por cima do conteúdo */
  [mqCelular, mqTablet].forEach(function (mq) {
    if (mq.addEventListener) mq.addEventListener("change", function () { raizHtml.classList.remove("menu-aberto", "menu-expandido"); });
  });

  /* ------------------------------------------------------------ barra de progresso da navegação */
  function inicioCarregamento() {
    carregando = carregando || document.getElementById("carregando");
    if (!carregando) return;
    carregando.classList.remove("fim");
    void carregando.offsetWidth;
    carregando.classList.add("ativo");
  }
  function fimCarregamento() {
    if (!carregando) return;
    carregando.classList.remove("ativo");
    carregando.classList.add("fim");
  }

  /* ------------------------------------------------------------ troca de conteúdo */
  function trocarConteudo(html, url, empilhar) {
    var doc = new DOMParser().parseFromString(html, "text/html");
    var novo = doc.getElementById("app-main");
    var atual = document.getElementById("app-main");
    if (!novo || !atual) { window.location.href = url; return false; }
    atual.replaceWith(novo);
    var novoMenu = doc.getElementById("menu-principal");
    var menu = document.getElementById("menu-principal");
    if (novoMenu && menu) menu.innerHTML = novoMenu.innerHTML;
    document.title = doc.title;
    if (empilhar === "push") history.pushState({ nav: true }, "", url);
    else if (empilhar === "replace") history.replaceState({ nav: true }, "", url);
    fecharGaveta();
    window.scrollTo(0, 0);
    iniciar(novo);
    var foco = novo.querySelector("h1");
    if (foco) { foco.setAttribute("tabindex", "-1"); foco.focus({ preventScroll: true }); }
    return true;
  }

  function navegar(url, empilhar) {
    inicioCarregamento();
    return fetch(url, { credentials: "same-origin", headers: { "X-Navegacao": "1" } })
      .then(function (r) {
        var final = new URL(r.url);
        if (final.pathname === "/login" || !(r.headers.get("content-type") || "").includes("text/html")) {
          window.location.href = r.url; return;
        }
        return r.text().then(function (html) { trocarConteudo(html, r.url, empilhar === undefined ? "push" : empilhar); });
      })
      .catch(function () { window.location.href = url; })
      .finally(fimCarregamento);
  }

  function linkInterno(a) {
    if (!a || a.target || a.hasAttribute("download") || a.hasAttribute("data-nativo")) return false;
    var href = a.getAttribute("href");
    if (!href || href.charAt(0) === "#" || href.indexOf("mailto:") === 0) return false;
    var url = new URL(href, window.location.href); /* getAttribute: também funciona com <a> dentro de SVG */
    if (url.origin !== window.location.origin) return false;
    if (/^\/(static|api)\//.test(url.pathname) || /\/(xml|paginas\/\d+)$/.test(url.pathname)) return false;
    return true;
  }

  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target.closest("a");
    if (!linkInterno(a)) return;
    if (!document.getElementById("app-main")) return;
    ev.preventDefault();
    navegar(new URL(a.getAttribute("href"), window.location.href).toString());
  });

  window.addEventListener("popstate", function () {
    if (document.getElementById("app-main")) navegar(window.location.href, null);
  });

  /* ------------------------------------------------------------ formulários */
  function botaoDoEnvio(form, ev) {
    return (ev && ev.submitter) || form.querySelector("button:not([type=button]),input[type=submit]");
  }

  function enviarComProgresso(form, dados, botao) {
    var prog = form.querySelector(".progresso");
    var barra = prog && prog.querySelector(".progresso-barra i");
    var rotulo = prog && prog.querySelector("[data-progresso-texto]");
    var pct = prog && prog.querySelector("[data-progresso-pct]");
    if (prog) { prog.classList.add("ativo"); prog.classList.remove("processando"); }
    var xhr = new XMLHttpRequest();
    xhr.open("POST", form.action);
    xhr.setRequestHeader("X-Navegacao", "1");
    xhr.upload.onprogress = function (e) {
      if (!e.lengthComputable || !barra) return;
      var p = Math.round((e.loaded / e.total) * 100);
      barra.style.width = p + "%";
      if (pct) pct.textContent = p + "%";
      if (p >= 100 && prog) {
        prog.classList.add("processando");
        if (rotulo) rotulo.textContent = rotulo.getAttribute("data-processando") || "Processando…";
        if (pct) pct.textContent = "";
      }
    };
    xhr.onload = function () {
      fimCarregamento();
      var url = xhr.responseURL || form.action;
      if (new URL(url).pathname === "/login") { window.location.href = url; return; }
      trocarConteudo(xhr.responseText, url, url === form.action ? "replace" : "push");
    };
    xhr.onerror = function () { form.removeAttribute("data-enviando"); form.submit(); };
    inicioCarregamento();
    xhr.send(dados);
  }

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!(form instanceof HTMLFormElement) || form.hasAttribute("data-nativo")) return;
    if (!document.getElementById("app-main")) return;
    if (form.getAttribute("data-enviando")) { ev.preventDefault(); return; }
    var metodo = (form.getAttribute("method") || "get").toLowerCase();
    var botao = botaoDoEnvio(form, ev);
    ev.preventDefault();
    if (metodo === "get") {
      var url = new URL(form.action || window.location.href);
      url.search = new URLSearchParams(new FormData(form)).toString();
      navegar(url.toString());
      return;
    }
    var dados = new FormData(form);
    if (botao && botao.name) dados.append(botao.name, botao.value);
    form.setAttribute("data-enviando", "1");
    if (botao) botao.classList.add("carregando");
    if (form.querySelector("input[type=file]")) { enviarComProgresso(form, dados, botao); return; }
    inicioCarregamento();
    fetch(form.action, { method: "POST", body: dados, credentials: "same-origin", headers: { "X-Navegacao": "1" } })
      .then(function (r) {
        if (new URL(r.url).pathname === "/login") { window.location.href = r.url; return; }
        return r.text().then(function (html) {
          trocarConteudo(html, r.url, r.url === form.action ? "replace" : (r.url === window.location.href ? "replace" : "push"));
        });
      })
      .catch(function () { form.removeAttribute("data-enviando"); form.submit(); })
      .finally(fimCarregamento);
  });

  /* ------------------------------------------------------------ componentes da página */
  function iniciarUploads(raiz) {
    raiz.querySelectorAll(".zona-upload").forEach(function (zona) {
      var input = zona.querySelector("input[type=file]");
      var info = zona.querySelector(".selecionados");
      if (!input) return;
      function mostrar() {
        var n = input.files.length;
        if (!info) return;
        if (!n) { info.textContent = ""; return; }
        var total = 0;
        for (var i = 0; i < n; i++) total += input.files[i].size;
        info.textContent = n === 1 ? input.files[0].name + " · " + tamanho(total) : n + " arquivos · " + tamanho(total);
      }
      input.addEventListener("change", mostrar);
      ["dragenter", "dragover"].forEach(function (t) {
        zona.addEventListener(t, function (e) { e.preventDefault(); zona.classList.add("arrastando"); });
      });
      ["dragleave", "drop"].forEach(function (t) {
        zona.addEventListener(t, function (e) { e.preventDefault(); zona.classList.remove("arrastando"); });
      });
      zona.addEventListener("drop", function (e) { if (e.dataTransfer.files.length) { input.files = e.dataTransfer.files; mostrar(); } });
    });
  }

  function tamanho(b) {
    if (b < 1024) return b + " B";
    if (b < 1048576) return Math.round(b / 1024) + " KB";
    return (b / 1048576).toFixed(1).replace(".", ",") + " MB";
  }

  function iniciarAbas(raiz) {
    raiz.querySelectorAll("[data-abas]").forEach(function (grupo) {
      var abas = grupo.querySelectorAll("[data-aba]");
      abas.forEach(function (aba) {
        aba.addEventListener("click", function (e) {
          var alvo = aba.getAttribute("data-aba");
          var painel = document.getElementById(alvo);
          if (!painel) return;
          e.preventDefault();
          abas.forEach(function (x) { x.classList.toggle("ativa", x === aba); x.setAttribute("aria-selected", x === aba); });
          grupo.parentElement.querySelectorAll(".painel-aba").forEach(function (p) { p.hidden = p.id !== alvo; });
          var url = new URL(window.location.href);
          url.searchParams.set("aba", aba.getAttribute("data-chave") || alvo);
          history.replaceState(history.state, "", url);
        });
      });
    });
  }

  var tip = null;
  function iniciarTooltips(raiz) {
    raiz.querySelectorAll("[data-tip]").forEach(function (el) {
      function mostrar(e) {
        tip = tip || Object.assign(document.body.appendChild(document.createElement("div")), { className: "tooltip", role: "tooltip" });
        var partes = el.getAttribute("data-tip").split("|");
        tip.innerHTML = "";
        var t = document.createElement("strong"); t.textContent = partes.shift(); tip.appendChild(t);
        tip.appendChild(document.createTextNode(partes.join("\n")));
        tip.classList.add("visivel");
        el.classList.add("foco");
        posicionar(e);
      }
      function posicionar(e) {
        if (!tip) return;
        var r = el.getBoundingClientRect();
        var x = e && e.clientX ? e.clientX : r.left + r.width / 2;
        var y = e && e.clientY ? e.clientY : r.top;
        tip.style.left = Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, x - tip.offsetWidth / 2)) + "px";
        tip.style.top = Math.max(8, y - tip.offsetHeight - 14) + "px";
      }
      function esconder() { if (tip) tip.classList.remove("visivel"); el.classList.remove("foco"); }
      el.addEventListener("mouseenter", mostrar);
      el.addEventListener("mousemove", posicionar);
      el.addEventListener("mouseleave", esconder);
      el.addEventListener("focus", mostrar);
      el.addEventListener("blur", esconder);
    });
  }

  /* Filtros dos Relatórios: período personalizado mostra as datas; trocar uma lista aplica o filtro. */
  function iniciarFiltrosRelatorio(raiz) {
    raiz.querySelectorAll("[data-filtros-rel]").forEach(function (form) {
      var periodo = form.querySelector("[data-periodo]");
      var datas = form.querySelector("[data-datas]");
      form.querySelectorAll("select").forEach(function (sel) {
        sel.addEventListener("change", function () {
          if (sel === periodo && periodo.value === "personalizado") {
            if (datas) {
              datas.classList.remove("oculto");
              datas.querySelectorAll("input").forEach(function (i) { i.disabled = false; });
              var de = datas.querySelector("input"); if (de) de.focus();
            }
            return;
          }
          if (form.requestSubmit) form.requestSubmit(); else form.submit();
        });
      });
      if (datas) datas.querySelectorAll("input").forEach(function (inp) {
        inp.addEventListener("change", function () { if (periodo) periodo.value = "personalizado"; });
      });
    });
  }

  function iniciar(raiz) {
    iniciarFiltrosRelatorio(raiz);
    iniciarUploads(raiz);
    iniciarAbas(raiz);
    iniciarTooltips(raiz);
    var btn = raiz.querySelector("#menu-btn");
    if (btn) btn.addEventListener("click", abrirGaveta);
  }

  document.addEventListener("DOMContentLoaded", function () {
    var recolher = document.getElementById("recolher-menu");
    if (recolher) recolher.addEventListener("click", alternarMenu);
    var fechar = document.getElementById("fechar-menu");
    if (fechar) fechar.addEventListener("click", fecharGaveta);
    var fundo = document.getElementById("fundo-menu");
    if (fundo) fundo.addEventListener("click", fecharGaveta);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") fecharGaveta(); });
    if (document.getElementById("app-main")) history.replaceState({ nav: true }, "", window.location.href);
    iniciar(document);
  });
})();
