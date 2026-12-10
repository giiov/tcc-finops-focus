#histórico das conversões do usuário: guarda só os dados da conversão (nome, formato, linhas,
#tamanho e data). os arquivos originais e FOCUS ficam no Storage privado.

import io
import json
import logging
import math
import os
import tempfile
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
import pandas as pd

from src.armazenamento import (
    TAMANHO_BLOCO,
    apagar_arquivos,
    abrir_download_stream,
    caminho_do_arquivo,
    guardar_arquivo,
    guardar_arquivo_stream,
)
from src.autenticacao import UsuarioAtual, usuario_atual
from src.leitura import CONTENT_TYPES, obter_extensao

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversoes", tags=["conversoes"])

#mesmo limite do banco (db/006) para o nome do arquivo
TAMANHO_MAXIMO_NOME = 255
TAMANHO_MAXIMO_PAGINA = 100


class FalhaAoSalvarConversao(Exception):
    """A conversão terminou, mas os dados necessários não puderam ser persistidos."""


def registrar_conversao(
    usuario: UsuarioAtual,
    nome_arquivo: str | None,
    formato: str,
    total_linhas: int,
    conteudo: bytes,
    df_focus,
) -> str:
    # Guarda a origem e o CSV FOCUS privado; o temporário evita serializar toda a
    # tabela para bytes e depender do disco efêmero do Render após a resposta.

    #o nome vem do cliente, então ficamos só com o nome do arquivo (sem pastas) e cortamos o tamanho
    nome = os.path.basename((nome_arquivo or "").replace("\\", "/")).strip() or "arquivo.csv"

    extensao = obter_extensao(nome)
    if extensao not in CONTENT_TYPES:
        extensao = ".csv"

    #o id é criado aqui, e não pelo banco, para o caminho do arquivo já nascer com ele
    #(a tabela conversoes não tem policy de UPDATE: gravar o caminho depois não funcionaria)
    conversao_id = str(uuid4())
    caminho = caminho_do_arquivo(usuario, conversao_id, extensao)
    caminho_focus = caminho_do_arquivo(usuario, f"{conversao_id}_focus", ".csv")

    # O arquivo original é opcional para a tabela, mas continua disponível para a Ada.
    if not guardar_arquivo(usuario, caminho, conteudo, CONTENT_TYPES[extensao]):
        caminho = None

    try:
        with tempfile.TemporaryFile(mode="w+b") as csv_focus:
            texto_csv = io.TextIOWrapper(csv_focus, encoding="utf-8", newline="")
            try:
                df_focus.to_csv(
                    texto_csv,
                    index=False,
                    chunksize=5000,
                )
                texto_csv.flush()
            finally:
                texto_csv.detach()

            tamanho_focus = os.fstat(csv_focus.fileno()).st_size
            foco_salvo = guardar_arquivo_stream(
                usuario,
                caminho_focus,
                csv_focus,
                tamanho_focus,
                "text/csv; charset=utf-8",
            )
            if not foco_salvo:
                raise FalhaAoSalvarConversao(
                    "Não foi possível guardar a tabela convertida no Storage. Tente novamente."
                )

    except FalhaAoSalvarConversao:
        apagar_arquivos(
            usuario,
            [item for item in (caminho, caminho_focus) if item],
        )
        raise
    except Exception as erro:
        apagar_arquivos(usuario, [item for item in (caminho, caminho_focus) if item])
        logger.warning("Não foi possível preparar o CSV convertido", exc_info=True)
        raise FalhaAoSalvarConversao(
            "Não foi possível preparar a tabela convertida para armazenamento."
        ) from erro

    try:
        resposta = (
            usuario.banco.table("conversoes")
            .insert(
                {
                    "id": conversao_id,
                    "nome_arquivo": nome[:TAMANHO_MAXIMO_NOME],
                    "formato": formato,
                    "total_linhas": total_linhas,
                    "tamanho_bytes": len(conteudo),
                    "arquivo_path": caminho,
                }
            )
    .execute()
    )
        return resposta.data[0]["id"]
    except Exception as erro:
        logger.warning("Não foi possível gravar o histórico da conversão", exc_info=True)
        apagar_arquivos(
            usuario,
            [item for item in (caminho, caminho_focus) if item],
        )
        raise FalhaAoSalvarConversao(
            "Não foi possível registrar a conversão. Tente novamente."
        ) from erro


@router.get("")
def listar_conversoes(
    limite: int = Query(default=50, ge=1, le=100),
    inicio: int = Query(default=0, ge=0),
    usuario: UsuarioAtual = Depends(usuario_atual),
):
    #da conversão mais recente para a mais antiga; limite e inicio permitem paginar
    #o range do supabase é inclusivo nas duas pontas
    resposta = (
        usuario.banco.table("conversoes")
                .select("id, nome_arquivo, formato, total_linhas, tamanho_bytes, criado_em, arquivo_path")
        .order("criado_em", desc=True)
        .range(inicio, inicio + limite - 1)
        .execute()
    )

    # O caminho do original e detalhe interno; o front so precisa saber se esta salvo.
    itens = []
    for linha in resposta.data:
        linha["tem_arquivo"] = linha.pop("arquivo_path") is not None
        itens.append(linha)
    return itens


def _buscar_conversao_com_dados(usuario: UsuarioAtual, conversao_id: UUID) -> dict:
    # A consulta usa o token do usuario; o RLS so retorna conversoes proprias.
    resposta = (
        usuario.banco.table("conversoes")
        .select("id, formato, total_linhas")
        .eq("id", str(conversao_id))
        .execute()
    )
    if not resposta.data:
        raise HTTPException(status_code=404, detail="Conversao nao encontrada.")
    return resposta.data[0]


def _ler_csv_focus(usuario: UsuarioAtual, caminho: str, pagina: int, tamanho: int):
    # O arquivo temporario evita manter os bytes do CSV na memoria durante o parse.
    # skiprows/nrows limitam a leitura do pandas as linhas pedidas para esta pagina.
    with tempfile.TemporaryFile(mode="w+b") as temporario:
        with abrir_download_stream(usuario, caminho) as resposta:
            resposta.raise_for_status()
            for bloco in resposta.iter_bytes(chunk_size=TAMANHO_BLOCO):
                temporario.write(bloco)

        temporario.seek(0)
        inicio = (pagina - 1) * tamanho
        return pd.read_csv(
            temporario,
            skiprows=range(1, inicio + 1),
            nrows=tamanho,
        )


@router.get("/{conversao_id}/dados")
def obter_pagina_dados(
    conversao_id: UUID,
    pagina: int = Query(default=1, ge=1),
    tamanho: int = Query(default=50, ge=1, le=TAMANHO_MAXIMO_PAGINA),
    usuario: UsuarioAtual = Depends(usuario_atual),
):
    conversao = _buscar_conversao_com_dados(usuario, conversao_id)
    caminho = caminho_do_arquivo(usuario, f"{conversao_id}_focus", ".csv")

    try:
        dados = _ler_csv_focus(usuario, caminho, pagina, tamanho)
    except Exception as erro:
        logger.warning("Falha ao ler uma pagina da tabela FOCUS", exc_info=True)
        raise HTTPException(
            status_code=502,
            detail="Nao foi possivel carregar esta pagina da tabela agora.",
        ) from erro

    # to_json converte tipos numpy/datas e valores vazios para tipos JSON comuns.
    registros = json.loads(dados.to_json(orient="records", date_format="iso"))
    total_linhas = conversao["total_linhas"]
    total_paginas = math.ceil(total_linhas / tamanho) if total_linhas else 0

    return {
        "conversao_id": str(conversao_id),
        "formato": conversao["formato"],
        "pagina": pagina,
        "tamanho": tamanho,
        "total_linhas": total_linhas,
        "total_paginas": total_paginas,
        "colunas": list(dados.columns),
        "linhas": registros,
    }


@router.get("/{conversao_id}/download")
def baixar_tabela_completa(
    conversao_id: UUID,
    usuario: UsuarioAtual = Depends(usuario_atual),
):
    conversao = _buscar_conversao_com_dados(usuario, conversao_id)
    caminho = caminho_do_arquivo(usuario, f"{conversao_id}_focus", ".csv")

    # O arquivo continua no Storage; a resposta transmite os blocos ao navegador.
    contexto_stream = abrir_download_stream(usuario, caminho)
    resposta_storage = None
    try:
        resposta_storage = contexto_stream.__enter__()
        resposta_storage.raise_for_status()
    except Exception as erro:
        if resposta_storage is not None:
            contexto_stream.__exit__(type(erro), erro, erro.__traceback__)
        logger.warning("Falha ao ler uma pagina da tabela FOCUS", exc_info=True)
        raise HTTPException(
            status_code=502,
            detail="Nao foi possivel iniciar o download do CSV agora.",
        ) from erro

    def blocos_csv():
        try:
            yield from resposta_storage.iter_bytes(chunk_size=TAMANHO_BLOCO)
        finally:
            contexto_stream.__exit__(None, None, None)

    return StreamingResponse(
        blocos_csv(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="focus_{conversao["formato"]}.csv"'},
    )


@router.delete("", status_code=204)
def limpar_historico(usuario: UsuarioAtual = Depends(usuario_atual)):
    #antes de apagar as linhas, anota os caminhos: depois que a linha some, o caminho some junto
    caminhos = _caminhos_dos_arquivos(usuario)

    usuario.banco.table("conversoes").delete().eq("user_id", usuario.id).execute()

    apagar_arquivos(usuario, caminhos)


@router.delete("/{conversao_id}", status_code=204)
def apagar_conversao(conversao_id: UUID, usuario: UsuarioAtual = Depends(usuario_atual)):
    resposta = (
        usuario.banco.table("conversoes")
        .delete()
        .eq("id", str(conversao_id))
        .execute()
    )
    if not resposta.data:
        raise HTTPException(status_code=404, detail="Registro não encontrado.")

    #o delete devolve a linha apagada, então o caminho do arquivo vem junto
    caminhos = [resposta.data[0].get("arquivo_path")]
    caminhos.append(caminho_do_arquivo(usuario, f"{conversao_id}_focus", ".csv"))
    caminhos = [caminho for caminho in caminhos if caminho]
    apagar_arquivos(usuario, caminhos)


def _caminhos_dos_arquivos(usuario: UsuarioAtual) -> list[str]:
    # O nome previsivel permite remover o CSV sem guardar o caminho no banco.
    resposta = (
        usuario.banco.table("conversoes")
        .select("id, arquivo_path")
        .execute()
    )
    caminhos = []
    for linha in resposta.data:
        if linha.get("arquivo_path"):
            caminhos.append(linha["arquivo_path"])
        caminhos.append(caminho_do_arquivo(usuario, f"{linha['id']}_focus", ".csv"))
    return caminhos
