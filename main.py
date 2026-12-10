import os
from threading import Lock

from dotenv import load_dotenv

# lê o .env antes de qualquer outra coisa; no render não há .env e isso não faz nada
load_dotenv()

from src.leitura import EXTENSOES_ACEITAS, ArquivoIlegivel, obter_extensao
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from src.autenticacao import UsuarioAtual, usuario_atual
from src.conversao import (
    FormatoNaoReconhecido,
    colunas_focus_preenchidas,
    converter_bytes,
    custo_por_categoria,
    custo_por_dia,
    custo_por_servico,
    custo_por_tag,
    custo_por_tipo_cobranca,
    custo_por_tipo_recurso,
    resumo_custos,
    tabela_para_registros,
    tipos_de_custo,
    top_recursos,
)
from src.rotas_conversas import router as rotas_conversas
from src.rotas_conversoes import (
    FalhaAoSalvarConversao,
    registrar_conversao,
    router as rotas_conversoes,
)

# Mesmo limite do frontend. O servidor confere também, pois a validação do navegador pode ser burlada.
LIMITE_MB = 10

# A conversão devolve apenas uma prévia curta; a tabela completa sai pelas rotas paginadas.
LINHAS_AMOSTRA = 5

# O pandas pode usar muita memória durante uma conversão. Como o Render gratuito tem
# 512 MB, este Lock impede que duas conversões ocupem essa memória ao mesmo tempo.
LOCK_CONVERSAO = Lock()

app = FastAPI(title="FOCUS Multi-Cloud API")

#CORS: o navegador só deixa o site em localhost:5173 (vite) falar com a api em localhost:8000
#se a api não autorizar essa origem. FRONTEND_URLS permite acrescentar o endereço do vercel depois
origens = ["http://localhost:5173", "http://127.0.0.1:5173"]
origens += [u.strip() for u in os.getenv("FRONTEND_URLS", "").split(",") if u.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origens,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(rotas_conversas)
app.include_router(rotas_conversoes)


@app.get("/")
def status():
    #rota para testar rápido se a api está de pé
    return {"status": "ok"}


@app.get("/eu")
def eu(usuario: UsuarioAtual = Depends(usuario_atual)):
    #devolve o id de quem está logado; serve para o front (e para testes) confirmarem o token
    return {"id": usuario.id}


#def comum (e não async def): o pandas é bloqueante, e assim o fastapi roda a função em outra thread
#sem travar as outras requisições
@app.post("/converter")
def converter(
    arquivo: UploadFile = File(...),
    usuario: UsuarioAtual = Depends(usuario_atual),
):
    # Esta rota é síncrona e roda em uma thread do FastAPI. Se outra conversão já
    # estiver usando o Lock, esta thread espera até ele ser liberado; não retorna erro.
    # A seção crítica cobre leitura, conversão e armazenamento para limitar o pico de RAM.
    with LOCK_CONVERSAO:
        return _processar_conversao(arquivo, usuario)


def _processar_conversao(arquivo: UploadFile, usuario: UsuarioAtual):
    extensao = obter_extensao(arquivo.filename)
    if extensao not in EXTENSOES_ACEITAS:
        raise HTTPException(
            status_code=400,
            detail="Envie um arquivo .csv, .parquet, .xlsx ou .json.",
        )

    # Lê no máximo 1 byte além do limite para detectar excesso sem carregar um arquivo
    # maior inteiro na memória. A leitura de limite + 1 byte é mantida de propósito.
    limite_bytes = LIMITE_MB * 1024 * 1024
    conteudo = arquivo.file.read(limite_bytes + 1)

    if len(conteudo) > limite_bytes:
        raise HTTPException(status_code=413, detail=f"O arquivo passa do limite de {LIMITE_MB} MB.")

    try:
        formato, df_focus, identificadas = converter_bytes(conteudo, extensao)
    except ArquivoIlegivel:
        raise HTTPException(status_code=400, detail="Não consegui ler o arquivo enviado.")
    except FormatoNaoReconhecido:
        raise HTTPException(status_code=422, detail="Não foi possível identificar o provedor do arquivo.")
    
    #o histórico (e o arquivo no storage) é gravado só depois de a conversão dar certo
    try:
        conversao_id = registrar_conversao(
            usuario, arquivo.filename, formato, len(df_focus), conteudo, df_focus
        )
    except FalhaAoSalvarConversao as erro:
        raise HTTPException(status_code=503, detail=str(erro)) from erro

    # O original já foi salvo no Storage; liberar os bytes antes de calcular os resumos
    # evita mantê-los junto com o DataFrame durante o restante da resposta.
    del conteudo

    resposta = {
        "conversao_id": conversao_id,
        "formato": formato,
        "total_linhas": len(df_focus),
        "colunas": list(df_focus.columns),
        #colunas do csv original que foram reconhecidas (origem -> FOCUS) e as colunas FOCUS que saíram com valor
        "colunas_identificadas": identificadas,
        "colunas_focus_preenchidas": colunas_focus_preenchidas(df_focus),
        "amostra": tabela_para_registros(df_focus, LINHAS_AMOSTRA),
        "graficos": {
            "custo_por_servico": custo_por_servico(df_focus),
            "custo_por_dia": custo_por_dia(df_focus),
            "custo_por_categoria": custo_por_categoria(df_focus),
            "custo_por_tipo_cobranca": custo_por_tipo_cobranca(df_focus),
            "tipos_de_custo": tipos_de_custo(df_focus),
            "custo_por_tipo_recurso": custo_por_tipo_recurso(df_focus),
            "top_recursos": top_recursos(df_focus),
            "custo_por_tag": custo_por_tag(df_focus),
            "resumo": resumo_custos(df_focus),
        },
    }

    # A resposta contém só metadados, amostra e agregações; o DataFrame completo já foi
    # persistido no Storage e pode ser liberado antes de o FastAPI serializar o JSON.
    del df_focus
    return resposta
