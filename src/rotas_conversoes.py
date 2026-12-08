#histórico das conversões do usuário: guarda só os dados da conversão (nome, formato, linhas,
#tamanho e data). o arquivo em si não é guardado

import logging
import os
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query

from src.armazenamento import apagar_arquivos, caminho_do_arquivo, guardar_arquivo
from src.autenticacao import UsuarioAtual, usuario_atual
from src.leitura import CONTENT_TYPES, obter_extensao

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/conversoes", tags=["conversoes"])

#mesmo limite do banco (db/006) para o nome do arquivo
TAMANHO_MAXIMO_NOME = 255


def registrar_conversao(
    usuario: UsuarioAtual,
    nome_arquivo: str | None,
    formato: str,
    total_linhas: int,
    conteudo: bytes,
) -> str | None:
    #guarda o CSV no storage, grava uma linha no histórico e devolve o id dela, ou None se não conseguir gravar
    #o histórico é um extra: se o banco ou o storage falharem, o usuário ainda recebe a conversão que pediu

    #o nome vem do cliente, então ficamos só com o nome do arquivo (sem pastas) e cortamos o tamanho
    nome = os.path.basename((nome_arquivo or "").replace("\\", "/")).strip() or "arquivo.csv"

    extensao = obter_extensao(nome)
    if extensao not in CONTENT_TYPES:
        extensao = ".csv"

    #o id é criado aqui, e não pelo banco, para o caminho do arquivo já nascer com ele
    #(a tabela conversoes não tem policy de UPDATE: gravar o caminho depois não funcionaria)
    conversao_id = str(uuid4())
    caminho = caminho_do_arquivo(usuario, conversao_id, extensao)

    #primeiro o arquivo; se o upload falhar, a conversão entra no histórico sem arquivo (arquivo_path vazio)
    if not guardar_arquivo(usuario, caminho, conteudo, CONTENT_TYPES[extensao]):
        caminho = None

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
    except Exception:
        logger.warning("Não foi possível gravar o histórico da conversão", exc_info=True)
        #sem linha no histórico, o arquivo guardado ficaria órfão: apaga
        if caminho:
            apagar_arquivos(usuario, [caminho])
        return None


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

    #o caminho no storage é detalhe interno: o front só precisa saber se existe arquivo guardado
    itens = []
    for linha in resposta.data:
        linha["tem_arquivo"] = linha.pop("arquivo_path") is not None
        itens.append(linha)
    return itens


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
    caminho = resposta.data[0].get("arquivo_path")
    if caminho:
        apagar_arquivos(usuario, [caminho])


def _caminhos_dos_arquivos(usuario: UsuarioAtual) -> list[str]:
    resposta = (
        usuario.banco.table("conversoes")
        .select("arquivo_path")
        .not_.is_("arquivo_path", "null")
        .execute()
    )
    return [linha["arquivo_path"] for linha in resposta.data]