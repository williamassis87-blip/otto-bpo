"""Relatórios gerenciais e operacionais do Otto.

Todos os números vêm do banco (nada estimado, exceto as horas economizadas, que são
explicitamente uma estimativa com tempo manual de referência configurado pela administração).

- filtros.py: período (hoje, ontem, 7 dias, 30 dias, personalizado), restaurante e operador.
- dados.py: visão unificada de NF-e (XML) e notinhas, com as mesmas definições para todos os relatórios.
- secoes.py: os seis relatórios; cada indicador guarda a lista de documentos que o compõem (drill-down).
- exportar.py: CSV, Excel e PDF com os filtros selecionados.
"""
