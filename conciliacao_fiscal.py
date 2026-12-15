"""Consultas de NFS-e no Asaas em modo somente leitura."""
from calendar import monthrange
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
import re

from requests import RequestException


NOTA_EMITIDA = "Emitida"
NOTA_SEM_LINK = "Nota emitida, link indisponível"
NOTA_NAO_EMITIDA = "Sem nota emitida"
NOTA_NAO_VERIFICADA = "Não foi possível verificar a nota"
NOTA_PENDENTE = "Nota pendente no Asaas"
NOTA_COM_ERRO = "Erro na emissão da nota no Asaas"
NOTA_CANCELADA = "Nota cancelada"

class ErroHTTPAsaas(RuntimeError):
    def __init__(self, acao, codigo):
        self.codigo = codigo
        super().__init__(
            f"Asaas recusou {acao} (HTTP {codigo}). Confira o pagamento e a conta emissora."
        )


def _dados_resposta(resposta, acao):
    if not resposta.ok:
        raise ErroHTTPAsaas(acao, resposta.status_code)
    try:
        dados = resposta.json()
    except ValueError as exc:
        raise RuntimeError(f"Resposta não legível ao {acao}.") from exc
    if not isinstance(dados, dict):
        raise RuntimeError(f"Resposta inesperada ao {acao}.")
    return dados


def _listar_nfse(base_url, headers, filtros, get):
    offset = 0
    for _ in range(50):
        corpo = _dados_resposta(
            get(
                base_url.rstrip("/") + "/invoices",
                headers=headers,
                params={**filtros, "offset": offset, "limit": 100},
                timeout=20,
            ),
            "consultar as notas fiscais",
        )
        pagina = corpo.get("data")
        if not isinstance(pagina, list) or any(not isinstance(item, dict) for item in pagina):
            raise RuntimeError("O Asaas não retornou lista válida de notas.")
        yield from pagina
        if not corpo.get("hasMore"):
            return
        if not pagina:
            raise RuntimeError("Paginação de NFS-e inconclusiva.")
        offset += len(pagina)
    raise RuntimeError("Consulta de NFS-e excedeu limite seguro de páginas.")


def consultar_nfse_por_mes(base_url, headers, ano, mes, get):
    """Lista NFS-e autorizadas cuja data de emissão está no mês escolhido."""
    inicio = date(ano, mes, 1).isoformat()
    fim = date(ano, mes, monthrange(ano, mes)[1]).isoformat()
    periodo = {"effectiveDate[Ge]": inicio, "effectiveDate[Le]": fim}
    headers = {**headers, "User-Agent": "Extrator-Lider"}
    try:
        notas_asaas = list(_listar_nfse(base_url, headers, {**periodo, "status": "AUTHORIZED"}, get))
    except ErroHTTPAsaas as erro:
        if erro.codigo not in (400, 422):
            raise
        # Se o Asaas rejeitar a combinação de filtros, mantenha o período
        # e verifique a autorização nas notas retornadas.
        notas_asaas = _listar_nfse(base_url, headers, periodo, get)

    notas = []
    for nota in notas_asaas:
        if nota.get("status") != "AUTHORIZED":
            continue
        try:
            emissao = datetime.fromisoformat(str(nota.get("effectiveDate") or "")).date().isoformat()
        except ValueError as exc:
            raise RuntimeError("O Asaas retornou uma nota com data de emissão inválida.") from exc
        if inicio <= emissao <= fim:
            notas.append({**nota, "effectiveDate": emissao})
    return sorted(notas, key=lambda nota: nota["effectiveDate"], reverse=True)


def consultar_nfse_por_pagamento(base_url, headers, payment_id, get):
    """Consulta uma cobrança e todas as notas vinculadas, sem POST nem PUT."""
    if not re.fullmatch(r"pay_[A-Za-z0-9][A-Za-z0-9_]*", str(payment_id or "")):
        raise ValueError("Informe um ID de cobrança válido, iniciado por pay_.")
    base = base_url.rstrip("/")
    pagamento = _dados_resposta(
        get(
            base + "/payments/" + payment_id,
            headers=headers, timeout=20,
        ),
        "consultar a cobrança",
    )
    if pagamento.get("id") != payment_id:
        raise RuntimeError("A API retornou um pagamento diferente do solicitado.")
    referencia = str(pagamento.get("externalReference") or "")
    deve_emitir_nfse = "|NFSE|" in referencia
    notas = []
    for item in listar_nfse_vinculadas(base, headers, payment_id, get):
        notas.append({
            "id": str(item.get("id") or ""),
            "status": str(item.get("status") or "Não informado"),
        })
    return {
        "payment_id": payment_id,
        "payment_status": str(pagamento.get("status") or ""),
        "fiscal_solicitada_pelo_extrator": deve_emitir_nfse,
        "notas": notas,
    }


def listar_nfse_vinculadas(base_url, headers, payment_id, get):
    if not re.fullmatch(r"pay_[A-Za-z0-9][A-Za-z0-9_]*", str(payment_id or "")):
        raise ValueError("Informe um ID de cobrança válido, iniciado por pay_.")
    headers = {**headers, "User-Agent": "Extrator-Lider"}
    for nota in _listar_nfse(base_url, headers, {"payment": payment_id}, get):
        if nota.get("payment") != payment_id:
            raise RuntimeError("Nota fiscal divergente da cobrança consultada.")
        yield nota


def classificar_nfse_vinculadas(notas):
    autorizadas = [
        nota for nota in notas
        if nota.get("status") in {"AUTHORIZED", "PROCESSING_CANCELLATION", "CANCELLATION_DENIED"}
    ]
    for nota in sorted(autorizadas, key=lambda item: str(item.get("effectiveDate") or ""), reverse=True):
        pdf = str(nota.get("pdfUrl") or "").strip()
        if re.fullmatch(r"https://[^\s/]+(?:/[^\s]*)?", pdf):
            return NOTA_EMITIDA, pdf
    if autorizadas:
        return NOTA_SEM_LINK, None
    if not notas:
        return NOTA_NAO_EMITIDA, None
    situacoes = {nota.get("status") for nota in notas}
    if "ERROR" in situacoes:
        return NOTA_COM_ERRO, None
    if situacoes & {"SCHEDULED", "SYNCHRONIZED"}:
        return NOTA_PENDENTE, None
    if situacoes == {"CANCELED"}:
        return NOTA_CANCELADA, None
    return NOTA_NAO_VERIFICADA, None


def consultar_nfse_do_historico(base_url, headers, pagamentos, get, *, incluir_assinaturas=False):
    ids = list(dict.fromkeys(str(pagamento.get("id") or "") for pagamento in pagamentos))

    def consultar(payment_id):
        try:
            notas = list(listar_nfse_vinculadas(base_url, headers, payment_id, get))
            assinatura = frozenset(
                (str(nota.get("id") or ""), str(nota.get("status") or ""),
                 str(nota.get("number") or ""), str(nota.get("effectiveDate") or ""),
                 bool(nota.get("pdfUrl"))) for nota in notas
            )
            return classificar_nfse_vinculadas(notas), None, assinatura
        except ErroHTTPAsaas as erro:
            return (NOTA_NAO_VERIFICADA, None), erro.codigo, None
        except (RuntimeError, RequestException, ValueError):
            return (NOTA_NAO_VERIFICADA, None), None, None

    consultas = []
    if ids:
        primeiro = consultar(ids[0])
        # Uma falha de acesso ou de limite na primeira chamada afeta a conta toda.
        if primeiro[1] in {401, 403, 429}:
            consultas = [primeiro] * len(ids)
        else:
            with ThreadPoolExecutor(max_workers=4) as executor:
                consultas = [primeiro, *executor.map(consultar, ids[1:])]
    resultados = {payment_id: resultado for payment_id, (resultado, _, _) in zip(ids, consultas)}
    codigos = {codigo for _, codigo, _ in consultas if codigo is not None}
    if incluir_assinaturas:
        assinaturas = {payment_id: assinatura for payment_id, (_, _, assinatura) in zip(ids, consultas)}
        return resultados, codigos, assinaturas
    return resultados, codigos
