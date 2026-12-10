import json
import os
import tempfile

import pandas as pd

from src.mapping.detector import detectar_formato
from src.leitura import ArquivoIlegivel, ler_colunas, ler_tabela
from src.mapping.aws_mapping import AWS_MAPPING
from src.mapping.gcp_mapping import GCP_MAPPING
from src.mapping.azure_mapping import AZURE_MAPPING
from src.mapping.oracle_mapping import ORACLE_MAPPING
from src.converters.aws_converter import converter_aws
from src.converters.gcp_converter import converter_gcp
from src.converters.azure_converter import converter_azure
from src.converters.oracle_converter import converter_oracle

#cada formato detectado aponta para o conversor dele
#guardar em dicionário evita um if/elif para cada provedor
CONVERSORES = {
    "aws": converter_aws,
    "gcp": converter_gcp,
    "azure": converter_azure,
    "oracle": converter_oracle,
}

#o mapeamento de cada formato: coluna do csv de origem -> coluna FOCUS
MAPEAMENTOS = {
    "aws": AWS_MAPPING,
    "gcp": GCP_MAPPING,
    "azure": AZURE_MAPPING,
    "oracle": ORACLE_MAPPING,
}


class FormatoNaoReconhecido(Exception):
    #erro só nosso: o csv é válido, mas não parece ser de nenhum dos 4 provedores
    pass

def _converter_arquivo_com_colunas(caminho_arquivo):
    #detecta o provedor, chama o conversor certo e devolve (formato, tabela focus)
    #não sabe nada de web: recebe um caminho e devolve uma tabela, por isso dá para testar sem a api
    try:
        df_entrada = ler_tabela(caminho_arquivo)
        colunas_origem = list(df_entrada.columns)
        formato = detectar_formato(caminho_arquivo, colunas=colunas_origem)
    except ArquivoIlegivel:
        #arquivo ilegível: deixa subir como está, quem chamou decide o que responder
        raise
    except ValueError as erro:
        #o detector levanta ValueError quando nenhuma coluna bate com nenhum provedor
        raise FormatoNaoReconhecido(str(erro)) from erro

    identificadas = colunas_identificadas(caminho_arquivo, formato, colunas=colunas_origem)
    df_focus = CONVERSORES[formato](caminho_arquivo, df_entrada=df_entrada)
    return formato, df_focus, identificadas


def converter_arquivo(caminho_arquivo):
    # Mantém a resposta antiga (formato, tabela) para os outros usos do módulo.
    formato, df_focus, _ = _converter_arquivo_com_colunas(caminho_arquivo)
    return formato, df_focus

def converter_bytes(conteudo, extensao=".csv"):
    #o mesmo que converter_arquivo, mas a partir do conteúdo do arquivo em memória (bytes)
    #usado no upload e também quando a Ada reabre um arquivo guardado no storage
    #os conversores recebem um caminho, então salvamos numa pasta temporária;
    #o "with" apaga a pasta sozinho no fim, mesmo se der erro
    with tempfile.TemporaryDirectory() as pasta:
        caminho = os.path.join(pasta, f"entrada{extensao}")
        with open(caminho, "wb") as f:
            f.write(conteudo)

        formato, df_focus, identificadas = _converter_arquivo_com_colunas(caminho)

    return formato, df_focus, identificadas

def colunas_identificadas(caminho_arquivo, formato, colunas=None):
    #quais colunas do arquivo original foram reconhecidas e para qual coluna FOCUS cada uma foi
    colunas_origem = colunas if colunas is not None else ler_colunas(caminho_arquivo)
    mapa = MAPEAMENTOS[formato]
    return [{"origem": c, "focus": mapa[c]} for c in colunas_origem if c in mapa]


def colunas_focus_preenchidas(df_focus):
    #das colunas FOCUS da saída, quais têm pelo menos um valor (cada provedor preenche colunas diferentes)
    return [c for c in df_focus.columns if df_focus[c].notna().any()]


def tabela_para_registros(df, limite):
    #transforma as primeiras linhas da tabela em uma lista de dicionários que vira json
    #passar por to_json resolve NaN, NaT e datas, que o json normal do python não aceita
    return json.loads(df.head(limite).to_json(orient="records", date_format="iso"))

def _coluna_custo_analitico(df_focus):
    """Custo amortizado para análises de consumo; faturamento fica em BilledCost."""
    if "EffectiveCost" in df_focus.columns and df_focus["EffectiveCost"].notna().any():
        return "EffectiveCost"
    return "BilledCost"


def custo_por_servico(df_focus, limite=10):
    coluna_custo = _coluna_custo_analitico(df_focus)
    dados = df_focus.dropna(subset=["ServiceName"])
    soma = dados.groupby("ServiceName")[coluna_custo].sum().sort_values(ascending=False)
    if len(soma) > limite:
        soma = pd.concat([soma.head(limite), pd.Series({"Outros": soma.iloc[limite:].sum()})])
    return {"rotulos": [str(r) for r in soma.index], "valores": [round(float(v), 2) for v in soma.values]}

def _para_lista(soma):
    #funcao auxiliar (o "_" no começo avisa que é de uso interno deste arquivo)
    #transforma uma serie do pandas no formato rotulos/valores que a api devolve
    return {
        "rotulos": [str(r) for r in soma.index],
        "valores": [round(float(v), 2) for v in soma.values],
    }


def _tem_coluna(df_focus, coluna):
    #True só se a coluna existe E tem pelo menos um valor preenchido
    #cada provedor preenche colunas diferentes, então não podemos assumir que todas existem
    return coluna in df_focus.columns and df_focus[coluna].notna().any()


def _top_positivos(df_focus, coluna, limite=None, coluna_custo="BilledCost"):
    #soma o custo por "coluna", ignora grupos com total zero ou negativo e ordena do maior para o menor
    #rosca, treemap e ranking não conseguem desenhar valores negativos, por isso o filtro
    if not _tem_coluna(df_focus, coluna):
        return None
    soma = df_focus.groupby(coluna)[coluna_custo].sum()
    soma = soma[soma > 0].sort_values(ascending=False)
    if limite:
        soma = soma.head(limite)
    return soma if not soma.empty else None


def custo_por_dia(df_focus):
    #gráfico de área: evolução do custo no tempo
    if not _tem_coluna(df_focus, "ChargePeriodStart"):
        return None

    #transforma o texto em data; datas inválidas viram vazio em vez de dar erro
    #utc=True evita erro quando o arquivo mistura fusos horários
    datas = pd.to_datetime(df_focus["ChargePeriodStart"], errors="coerce", utc=True)

    #strftime corta a hora e deixa só "2026-10-01"; agrupa por esse dia e soma
    coluna_custo = _coluna_custo_analitico(df_focus)
    soma = df_focus.groupby(datas.dt.strftime("%Y-%m-%d"))[coluna_custo].sum()
    if soma.empty:
        return None

    #em gráfico de tempo a ordem é a informação: ordena pela data, e não pelo valor
    return _para_lista(soma.sort_index())


def custo_por_categoria(df_focus):
    #rosca: proporção do gasto por tipo de serviço (Compute, Storage, Networking...)
    coluna_custo = _coluna_custo_analitico(df_focus)
    dados = df_focus
    if "ChargeCategory" in dados.columns:
        dados = dados.loc[dados["ChargeCategory"].eq("Usage")]
    soma = _top_positivos(dados, "ServiceCategory", coluna_custo=coluna_custo)
    return _para_lista(soma) if soma is not None else None


def custo_por_tipo_cobranca(df_focus):
    #barras horizontais: uso, impostos, créditos...
    #aqui NÃO filtramos os negativos, porque os créditos é que queremos enxergar
    if not _tem_coluna(df_focus, "ChargeCategory") and not _tem_coluna(df_focus, "ChargeClass"):
        return None
    rotulo = (
        df_focus["ChargeCategory"].fillna("Não classificado").astype(str)
        if "ChargeCategory" in df_focus.columns
        else pd.Series("Não classificado", index=df_focus.index)
    )
    if "ChargeClass" in df_focus.columns:
        correcao = df_focus["ChargeClass"].eq("Correction")
        rotulo = rotulo.where(~correcao, rotulo + " (correção)")
    soma = df_focus.groupby(rotulo)["BilledCost"].sum()
    return _para_lista(soma.sort_values(ascending=False))


def tipos_de_custo(df_focus):
    #funil: do preço de tabela até o que foi realmente pago
    #o dicionário liga o nome da coluna FOCUS ao nome que aparece na tela
    colunas = {
        "ListCost": "Preço de lista",
        "ContractedCost": "Contratado",
        "BilledCost": "Cobrado",
        "EffectiveCost": "Efetivo",
    }
    presentes = []
    for coluna, nome in colunas.items():
        if _tem_coluna(df_focus, coluna):
            presentes.append((coluna, nome))
    if not presentes:
        return None
    base = df_focus.dropna(subset=[coluna for coluna, _ in presentes])
    rotulos = [nome for _, nome in presentes]
    valores = [round(float(base[coluna].sum()), 2) for coluna, _ in presentes]
    return {"rotulos": rotulos, "valores": valores} if rotulos else None


def custo_por_tipo_recurso(df_focus, limite=10):
    #treemap: quanto cada tipo de recurso custou (máquina virtual, disco, banco de dados...)
    #agrupamos por tipo, e não por conta, porque um arquivo costuma ter uma conta só
    #(um retângulo único, como no print) mas vários tipos de recurso
    soma = _top_positivos(df_focus, "ResourceType", limite, _coluna_custo_analitico(df_focus))
    return _para_lista(soma) if soma is not None else None


def top_recursos(df_focus, limite=5):
    #barras radiais: os recursos mais caros (uma máquina, um banco...)
    soma = _top_positivos(df_focus, "ResourceId", limite, _coluna_custo_analitico(df_focus))
    if soma is None:
        return None
    lista = _para_lista(soma)
    lista["rotulos_completos"] = lista["rotulos"].copy()
    #o id completo é enorme (um caminho inteiro); ficamos só com o pedaço depois da última "/"
    def rotulo_recurso(recurso):
        if recurso.lower().startswith("ocid1."):
            partes = recurso.split(".")
            tipo = partes[1] if len(partes) > 1 else "recurso"
            return f"{tipo} …{recurso[-6:]}"
        return recurso.rsplit("/", 1)[-1]

    lista["rotulos"] = [rotulo_recurso(r) for r in lista["rotulos"]]
    return lista


def custo_por_tag(df_focus, limite=8):
    #radar: gasto por valor de uma tag (equipe, ambiente, projeto...)
    if "Tags" not in df_focus.columns:
        return None

    def ler(valor):
        #a coluna Tags pode vir como dicionário ou como texto json; aceitamos os dois
        if isinstance(valor, dict):
            return valor
        if isinstance(valor, str):
            try:
                lido = json.loads(valor)
                return lido if isinstance(lido, dict) else {}
            except ValueError:
                return {}
        return {}

    tags = df_focus["Tags"].apply(ler)

    #descobre qual chave de tag aparece em mais linhas e usa essa (ex.: "ambiente")
    chaves = pd.Series([k for t in tags for k in t]).value_counts()
    if chaves.empty:
        return None
    maior_frequencia = chaves.max()
    chave = sorted(str(k) for k, n in chaves.items() if n == maior_frequencia)[0]

    #para cada linha pega o valor dessa tag (ou vazio, que o groupby ignora) e soma o custo
    valor_da_tag = tags.apply(lambda t: str(t[chave]) if chave in t else "(sem tag)")
    soma = df_focus.groupby(valor_da_tag)[_coluna_custo_analitico(df_focus)].sum()
    soma = soma[soma > 0].sort_values(ascending=False)
    if soma.empty:
        return None

    if "(sem tag)" in soma.index and len(soma) > limite:
        sem_tag = soma.loc["(sem tag)"]
        soma = pd.concat([soma.drop("(sem tag)").head(limite - 1), pd.Series({"(sem tag)": sem_tag})])
    else:
        soma = soma.head(limite)

    lista = _para_lista(soma)
    lista["chave"] = str(chave)
    return lista


def resumo_custos(df_focus):
    custo = df_focus["BilledCost"]
    moedas = sorted(str(m) for m in df_focus["BillingCurrency"].dropna().unique()) if _tem_coluna(df_focus, "BillingCurrency") else []
    moeda = moedas[0] if len(moedas) == 1 else None
    multiplas_moedas = len(moedas) > 1
    uso = df_focus.loc[df_focus["ChargeCategory"].eq("Usage")] if "ChargeCategory" in df_focus.columns else df_focus
    coluna_custo = _coluna_custo_analitico(df_focus)
    por_servico = uso.groupby("ServiceName")[coluna_custo].sum() if "ServiceName" in uso.columns else pd.Series(dtype=float)

    if "ChargeCategory" in df_focus.columns:
        creditos = float(df_focus.loc[df_focus["ChargeCategory"].eq("Credit"), "BilledCost"].sum())
        if "ServiceProviderName" in df_focus.columns and df_focus["ServiceProviderName"].eq("Google Cloud").any() and "ContractedCost" in df_focus.columns:
            creditos = float((df_focus["ContractedCost"] - df_focus["BilledCost"]).sum())
    else:
        creditos = 0.0

    return {
        "custo_total": None if multiplas_moedas else round(float(custo.sum()), 2),
        "qtd_servicos": int(uso["ServiceName"].nunique()) if "ServiceName" in uso.columns else 0,
        "servico_mais_caro": str(por_servico.idxmax()) if not por_servico.empty else None,
        "creditos": round(creditos, 2),
        "moeda": moeda,
        "moedas": moedas,
        "multiplas_moedas": multiplas_moedas,
    }
