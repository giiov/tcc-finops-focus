#a única responsabilidade deste arquivo é transformar um arquivo convertido em um TEXTO curto
#que a Ada consegue ler. a IA não "abre" arquivos: ela só enxerga o texto que mandamos no prompt,
#e esse texto tem limite (tokens). por isso mandamos um resumo calculado sobre a tabela inteira,
#e não as linhas cruas

from src.conversao import (
    custo_por_categoria,
    custo_por_dia,
    custo_por_servico,
    custo_por_tag,
    custo_por_tipo_cobranca,
    custo_por_tipo_recurso,
    resumo_custos,
    tipos_de_custo,
    top_recursos,
)

#as listas de cada bloco já vêm limitadas (5 a 10 itens) pelas funções de conversao.py;
#aqui limitamos só o mapeamento de colunas, que pode ter dezenas de itens
MAX_COLUNAS_MAPEADAS = 40

#nomes vêm do arquivo do usuário: cortamos para um nome gigante não gastar o limite do prompt
TAMANHO_MAX_ROTULO = 60


def _rotulo(valor):
    texto = " ".join(str(valor).split())
    if len(texto) > TAMANHO_MAX_ROTULO:
        return texto[:TAMANHO_MAX_ROTULO].rstrip() + "…"
    return texto


def _linhas_da_lista(dados, moeda):
    #dados é o formato {"rotulos": [...], "valores": [...]} que as funções de conversao.py devolvem
    return [f"- {_rotulo(r)}: {v:,.2f} {moeda}".strip() for r, v in zip(dados["rotulos"], dados["valores"])]


def montar_contexto_arquivo(nome_arquivo, formato, total_linhas, df_focus, identificadas):
    #devolve o texto que vai para o prompt da Ada
    #as contas (soma por serviço, por dia...) já existem para os gráficos: reaproveitamos
    resumo = resumo_custos(df_focus)
    moeda = resumo["moeda"] or ""

    partes = [
        f"Arquivo: {_rotulo(nome_arquivo)}",
        f"Provedor detectado: {formato.upper()}",
        f"Linhas na tabela FOCUS: {total_linhas:,}",
        "",
        "### Resumo geral (BilledCost)",
        f"- Custo total cobrado: {resumo['custo_total']:,.2f} {moeda}".rstrip(),
        f"- Quantidade de serviços: {resumo['qtd_servicos']}",
        f"- Serviço mais caro: {_rotulo(resumo['servico_mais_caro']) if resumo['servico_mais_caro'] else 'n/d'}",
        f"- Créditos e descontos (valores negativos): {resumo['creditos']:,.2f} {moeda}".rstrip(),
    ]

    #cada bloco só entra se o arquivo tiver aquela informação (cada provedor preenche colunas diferentes)
    blocos = [
        ("Custo por serviço (maiores)", custo_por_servico(df_focus)),
        ("Custo por categoria de serviço", custo_por_categoria(df_focus)),
        ("Custo por tipo de cobrança", custo_por_tipo_cobranca(df_focus)),
        ("Funil de custos (lista, contratado, cobrado, efetivo)", tipos_de_custo(df_focus)),
        ("Custo por tipo de recurso", custo_por_tipo_recurso(df_focus)),
        ("Recursos mais caros", top_recursos(df_focus)),
    ]

    for titulo, dados in blocos:
        if dados:
            partes += ["", f"### {titulo}"] + _linhas_da_lista(dados, moeda)

    tags = custo_por_tag(df_focus)
    if tags:
        partes += ["", f"### Custo por valor da tag '{_rotulo(tags['chave'])}'"] + _linhas_da_lista(tags, moeda)

    dias = custo_por_dia(df_focus)
    if dias and dias["rotulos"]:
        #a série diária inteira seria longa: damos o período e os 3 dias mais caros
        pares = sorted(zip(dias["rotulos"], dias["valores"]), key=lambda p: p[1], reverse=True)[:3]
        partes += [
            "",
            "### Período",
            f"- De {dias['rotulos'][0]} até {dias['rotulos'][-1]} ({len(dias['rotulos'])} dias com custo)",
            "- Dias mais caros: " + "; ".join(f"{d} ({v:,.2f} {moeda})".rstrip() for d, v in pares),
        ]

    preenchidas = [c for c in df_focus.columns if df_focus[c].notna().any()]
    partes += ["", "### Colunas FOCUS preenchidas", ", ".join(preenchidas)]

    if identificadas:
        mapa = [f"{i['origem']} -> {i['focus']}" for i in identificadas[:MAX_COLUNAS_MAPEADAS]]
        partes += ["", "### Mapeamento das colunas originais para o FOCUS", "; ".join(mapa)]

    return "\n".join(partes)