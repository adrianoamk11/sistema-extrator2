"""Consultas de NFS-e no Asaas em modo somente leitura."""
from calendar import monthrange
from datetime import date, datetime
import re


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
    for item in _listar_nfse(base, headers, {"payment": payment_id}, get):
        if item.get("payment") != payment_id:
            raise RuntimeError("Nota fiscal divergente da cobrança consultada.")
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
