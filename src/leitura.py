#centraliza a leitura de tabelas (.csv, .parquet, .xlsx e .json)
#para o detector, os conversores e a rota não repetirem código

import json
import os

import pandas as pd
import pyarrow.parquet as pq

CONTENT_TYPES = {
    ".csv": "text/csv",
    ".parquet": "application/octet-stream",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".json": "application/json",
}

EXTENSOES_ACEITAS = set(CONTENT_TYPES.keys())


class ArquivoIlegivel(Exception):
    #levantada quando o arquivo está corrompido ou não segue o formato da extensão
    pass


def obter_extensao(nome_arquivo: str | None) -> str:
    return os.path.splitext((nome_arquivo or "").strip())[1].lower()


def _ler_json(caminho_arquivo: str) -> pd.DataFrame:
    try:
        return pd.read_json(caminho_arquivo)
    except ValueError:
        #aceita também JSON Lines (um objeto JSON por linha)
        return pd.read_json(caminho_arquivo, lines=True)


def ler_tabela(caminho_arquivo: str) -> pd.DataFrame:
    extensao = obter_extensao(caminho_arquivo)
    try:
        if extensao == ".csv":
            return pd.read_csv(caminho_arquivo)
        if extensao == ".parquet":
            return pd.read_parquet(caminho_arquivo)
        if extensao == ".xlsx":
            return pd.read_excel(caminho_arquivo)
        if extensao == ".json":
            return _ler_json(caminho_arquivo)
    except (
        pd.errors.EmptyDataError,
        pd.errors.ParserError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        OSError,
    ) as erro:
        raise ArquivoIlegivel("Não consegui ler o arquivo enviado.") from erro

    raise ArquivoIlegivel(f"Extensão não suportada: {extensao}")


def ler_colunas(caminho_arquivo: str):
    extensao = obter_extensao(caminho_arquivo)
    try:
        if extensao == ".csv":
            return pd.read_csv(caminho_arquivo, nrows=0).columns
        if extensao == ".parquet":
            return pq.read_schema(caminho_arquivo).names
        if extensao == ".xlsx":
            return pd.read_excel(caminho_arquivo, nrows=0).columns
        if extensao == ".json":
            return _ler_json(caminho_arquivo).columns
    except (
        pd.errors.EmptyDataError,
        pd.errors.ParserError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        OSError,
    ) as erro:
        raise ArquivoIlegivel("Não consegui ler o arquivo enviado.") from erro

    raise ArquivoIlegivel(f"Extensão não suportada: {extensao}")