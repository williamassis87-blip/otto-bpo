"""Agente operacional ("funcionário digital").

Executa sozinho todo o trabalho repetitivo da entrada de notas: coleta, leitura,
BPO Guard, consulta SEFAZ e, depois das aprovações obrigatórias, a entrada no
Asura. Pessoas só atuam em exceções (registradas em `intervencoes`) e nas
aprovações que exigem responsabilidade humana.
"""
