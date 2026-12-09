#a única responsabilidade deste arquivo é guardar, buscar e apagar arquivos no bucket do Supabase
#fala direto com a api REST do Storage (via httpx), sempre com o token do usuário no cabeçalho:
#assim as policies do bucket (cada pessoa só mexe na própria pasta) continuam valendo

import logging
import os
from urllib.parse import quote

import httpx

from src.autenticacao import UsuarioAtual

logger = logging.getLogger(__name__)

BUCKET = "conversoes"

#tempo máximo de espera pelo storage (segundos); o upload de 50 MB é o caso mais lento
TIMEOUT = 60


def caminho_do_arquivo(usuario: UsuarioAtual, conversao_id: str, extensao: str = ".csv") -> str:
    #a primeira pasta TEM que ser o id do usuário: é isso que as policies do bucket conferem
    #o nome do arquivo é o id da conversão, e não o nome original: nomes de arquivo podem ter
    #acento, espaço ou caractere que o storage recusa, e dois uploads com o mesmo nome se sobrescreveriam
    return f"{usuario.id}/{conversao_id}{extensao}"


def _cabecalhos(usuario: UsuarioAtual) -> dict:
    #apikey identifica o projeto; Authorization identifica a pessoa (é ele que o RLS lê)
    return {
        "apikey": os.environ["SUPABASE_PUBLISHABLE_KEY"],
        "Authorization": f"Bearer {usuario.token}",
    }


def _url(caminho: str = "") -> str:
    base = os.environ["SUPABASE_URL"].rstrip("/")
    return f"{base}/storage/v1/object/{BUCKET}/{quote(caminho)}"


def guardar_arquivo(
    usuario: UsuarioAtual,
    caminho: str,
    conteudo: bytes,
    content_type: str = "text/csv",
) -> bool:
    #devolve True se guardou. o arquivo é um extra: se falhar, quem chamou segue sem ele
    try:
        resposta = httpx.post(
            _url(caminho),
            content=conteudo,
            headers={**_cabecalhos(usuario), "Content-Type": content_type},
            timeout=TIMEOUT,
        )
        resposta.raise_for_status()
        return True
    except Exception:
        logger.warning("Não foi possível guardar o arquivo no storage", exc_info=True)
        return False


def baixar_arquivo(usuario: UsuarioAtual, caminho: str) -> bytes | None:
    #devolve o conteúdo do arquivo, ou None se não conseguir (não existe, sem permissão, storage fora do ar)
    #"authenticated" no endereço = bucket privado, acessado com o token do usuário
    base = os.environ["SUPABASE_URL"].rstrip("/")
    url = f"{base}/storage/v1/object/authenticated/{BUCKET}/{quote(caminho)}"
    try:
        resposta = httpx.get(url, headers=_cabecalhos(usuario), timeout=TIMEOUT)
        resposta.raise_for_status()
        return resposta.content
    except Exception:
        logger.warning("Não foi possível baixar o arquivo do storage", exc_info=True)
        return None


def apagar_arquivos(usuario: UsuarioAtual, caminhos: list[str]) -> None:
    #apaga vários arquivos de uma vez; falhar aqui não pode impedir o usuário de apagar o histórico
    if not caminhos:
        return
    try:
        resposta = httpx.request(
            "DELETE",
            f"{os.environ['SUPABASE_URL'].rstrip('/')}/storage/v1/object/{BUCKET}",
            json={"prefixes": caminhos},
            headers=_cabecalhos(usuario),
            timeout=TIMEOUT,
        )
        resposta.raise_for_status()
    except Exception:
        logger.warning("Não foi possível apagar arquivos do storage", exc_info=True)