"""Geometria dos gráficos (SVG desenhado no servidor, compatível com a CSP). Cada barra é um link de drill-down."""
from __future__ import annotations


def eixo_max(v: float) -> int:
    """Topo do eixo 'redondo' (1, 2, 5 × 10^n) para marcas limpas."""
    if v <= 4:
        return 4
    passo = 1
    while True:
        for m in (1, 2, 5):
            if v <= m * passo * 4:
                return m * passo * 4
        passo *= 10


def colunas(pontos: list[dict], largura: int = 720, altura: int = 220) -> dict:
    """pontos: [{rotulo, valor, tip, href}]. Devolve barras com caminho SVG, marcas e alvos clicáveis."""
    n = max(len(pontos), 1)
    valores = [p["valor"] for p in pontos]
    topo = eixo_max(max(valores) if valores else 0)
    esq, base_y, topo_y = 38, altura - 28, 14
    banda = (largura - esq) / n
    barra = min(28.0, banda * 0.64)
    passo_rotulo = max(1, round(n / 12))
    barras = []
    for i, p in enumerate(pontos):
        v = p["valor"]
        h = 0 if not v else max(3.0, (base_y - topo_y) * v / topo)
        x = esq + i * banda + (banda - barra) / 2
        y = base_y - h
        r = min(4.0, h / 2, barra / 2)
        caminho = (f"M{x:.1f},{base_y}V{y + r:.1f}Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f}"
                   f"H{x + barra - r:.1f}Q{x + barra:.1f},{y:.1f} {x + barra:.1f},{y + r:.1f}V{base_y}Z") if v else ""
        barras.append({**p, "x": x, "y": y, "largura": barra, "caminho": caminho, "alvo_x": esq + i * banda,
                       "alvo_largura": banda, "mostrar_rotulo": (n - 1 - i) % passo_rotulo == 0})
    marcas = [{"valor": t, "y": base_y - (base_y - topo_y) * t / topo} for t in (0, topo // 2, topo)]
    maior = max(range(len(valores)), key=lambda i: valores[i]) if any(valores) else None
    return {"barras": barras, "marcas": marcas, "largura": largura, "altura": altura, "base_y": base_y, "esq": esq,
            "total": sum(valores), "maior": maior, "vazio": not any(valores)}


def barras_horizontais(itens: list[dict]) -> list[dict]:
    """itens: [{rotulo, valor, href, ...}] → acrescenta `largura` (classe .largura-N, múltiplo de 5)."""
    maior = max((i["valor"] for i in itens), default=0) or 1
    return [{**i, "largura": int(round(100 * i["valor"] / maior / 5) * 5) if i["valor"] else 0} for i in itens]
