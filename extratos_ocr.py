"""Reconhecimento e conferência de extratos em PDF sem camada de texto."""

import csv
import io
import os
import re
import subprocess
import unicodedata
from datetime import date
from threading import Lock

import fitz

# O cache do renderizador é compartilhado. Uma leitura pesada por processo
# evita multiplicar os picos quando várias sessões importam PDFs juntos.
LEITURA_OCR = Lock()

DATA_ASAAS = re.compile(r"\d{2}/\d{2}/\d{4}")
VALOR_BR = r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{2}"
VALOR_ASAAS = re.compile(r"(?:[Rr\d])?\$\s*([+-]?\s*" + VALOR_BR + r")$")
VALOR_INFINITE = re.compile(r"([+-]\s*" + VALOR_BR + r")$")
DATA_INFINITE = re.compile(r"^(\d{1,2})\s+([a-z]{3}),?\s+(\d{4})\s+")
HORA_INFINITE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d\s+")
MESES = dict(zip("jan fev mar abr mai jun jul ago set out nov dez".split(), range(1, 13)))


def normalizado(texto):
    return unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode()


def centavos(valor):
    return int(valor.replace(" ", "").replace(".", "").replace(",", ""))


def reconhecer(pagina, zoom, *, recorte=None, posicoes=False):
    """Processa uma página ou coluna por vez, limitando o paralelismo do OCR."""
    area = recorte or pagina.rect
    zoom = min(zoom, (8_000_000 / (area.width * area.height)) ** 0.5)
    try:
        imagem = pagina.get_pixmap(
            matrix=fitz.Matrix(zoom, zoom), clip=recorte, colorspace=fitz.csGRAY, alpha=False,
        )
        origem_x, origem_y = imagem.x, imagem.y
        png = imagem.tobytes("png")
        del imagem
    finally:
        # O Asaas pode representar cada caractere como uma pequena imagem.
        # Os objetos decodificados já usados não precisam ficar no cache.
        fitz.TOOLS.store_shrink(100)
    comando = ["tesseract", "stdin", "stdout", "--psm", "6"]
    if posicoes:
        comando.append("tsv")
    try:
        resultado = subprocess.run(
            comando, input=png, capture_output=True, check=True,
            timeout=45, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        ).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError) as erro:
        raise ValueError(
            "Não foi possível reconhecer o texto deste PDF. "
            "Confira a qualidade do arquivo ou use uma exportação com texto."
        ) from erro

    if not posicoes:
        return resultado.splitlines()
    return [
        (
            (int(linha["left"]) + origem_x) / zoom,
            (int(linha["top"]) + int(linha["height"]) / 2 + origem_y) / zoom,
            linha["text"],
        )
        for linha in csv.DictReader(io.StringIO(resultado), delimiter="\t")
        if linha["text"].strip()
    ]


def texto_por_linhas(palavras):
    linhas = []
    for x, y, texto in sorted(palavras, key=lambda palavra: palavra[1]):
        if not linhas or y - linhas[-1][0] > 2.5:
            linhas.append((y, []))
        linhas[-1][1].append((x, texto))
    return [" ".join(texto for _, texto in sorted(linha)) for _, linha in linhas]


def rotulo_valor(linha, padrao):
    encontrado = padrao.search(linha)
    if encontrado:
        return normalizado(linha[:encontrado.start()].strip()), centavos(encontrado[1])
    return "", None


def valor_na_linha(palavras, y):
    texto = " ".join(
        palavra[2] for palavra in sorted(palavras) if abs(palavra[1] - y) < 3
    )
    encontrado = VALOR_ASAAS.search(texto)
    return centavos(encontrado[1]) if encontrado else None


def ler_asaas_imagem(documento, *, progresso=None):
    registros = []
    saldos = {}
    paginas_com_falha = set()
    for pagina in documento:
        if progresso:
            progresso(pagina.number + 1, len(documento))
        palavras = reconhecer(pagina, 3, posicoes=True)
        largura = pagina.rect.width
        datas = sorted(
            (y, texto) for x, y, texto in palavras
            if x < largura * 0.17 and DATA_ASAAS.fullmatch(texto)
        )
        for linha in texto_por_linhas(palavras):
            rotulo, valor = rotulo_valor(linha, VALOR_ASAAS)
            if rotulo.startswith("saldo inicial"):
                saldos["inicial"] = valor
            elif rotulo.startswith("saldo final"):
                saldos["final"] = valor

        if not datas:
            continue
        inicio_coluna = largura * 0.84
        palavras_valor = [palavra for palavra in palavras if palavra[0] >= inicio_coluna]
        valores = [valor_na_linha(palavras_valor, y) for y, _ in datas]
        if None in valores:
            coluna = fitz.Rect(inicio_coluna, 0, largura, pagina.rect.height)
            palavras_coluna = reconhecer(pagina, 4, recorte=coluna, posicoes=True)
            # Usa a mesma coluna ampliada em toda a página quando o leitor
            # principal perde algum valor, mantendo a conferência por saldo.
            valores_coluna = [valor_na_linha(palavras_coluna, y) for y, _ in datas]
            valores = [
                ampliado if ampliado is not None else original
                for ampliado, original in zip(valores_coluna, valores)
            ]

        for indice, ((y, data), valor) in enumerate(zip(datas, valores)):
            if valor is None:
                paginas_com_falha.add(pagina.number + 1)
                continue

            topo = max(y - 12, (datas[indice - 1][0] + y) / 2) if indice else y - 12
            fundo = min(y + 12, (datas[indice + 1][0] + y) / 2) if indice + 1 < len(datas) else y + 12
            descricao = " ".join(texto_por_linhas(
                (x, centro, texto) for x, centro, texto in palavras
                if largura * 0.18 < x < inicio_coluna and topo < centro <= fundo
            ))
            if not descricao:
                paginas_com_falha.add(pagina.number + 1)
            descricao_normalizada = normalizado(descricao)
            if "recebida" in descricao_normalizada and "fatura" in descricao_normalizada:
                descricao = re.sub(
                    r"^.*?recebida\s*-\s*", "Cobrança recebida - ", descricao, count=1,
                    flags=re.IGNORECASE,
                )
            registros.append((data, descricao or "Descrição ilegível", valor))

    if not registros:
        raise ValueError("Não encontrei lançamentos legíveis no PDF do Asaas.")
    avisos = []
    if paginas_com_falha:
        paginas = ", ".join(str(numero) for numero in sorted(paginas_com_falha))
        avisos.append(f"Há lançamentos com campos ilegíveis nas páginas {paginas}.")
    if saldos.keys() != {"inicial", "final"}:
        avisos.append("Não foi possível identificar os saldos inicial e final no PDF.")
    else:
        diferenca = total_centavos(registros) - (saldos["final"] - saldos["inicial"])
        if diferenca:
            avisos.append(f"A soma dos lançamentos difere da variação dos saldos em {reais(abs(diferenca))}.")
    return registros, avisos


def ler_infinitepay_imagem(documento, *, progresso=None):
    registros = []
    declarados = {}
    avisos = []
    dia = ""
    reconhecido = False
    for pagina in documento:
        if progresso:
            progresso(pagina.number + 1, len(documento))
        for linha in reconhecer(pagina, 3):
            linha = " ".join(linha.split()).replace("−", "-")
            if "infinitepay" in normalizado(linha) or "cloudwalk" in normalizado(linha):
                reconhecido = True

            rotulo, valor = rotulo_valor(linha, VALOR_INFINITE)
            if not registros:
                for total in ("total de entradas", "total de saidas"):
                    if rotulo.endswith(total):
                        declarados[total] = valor

            data_encontrada = DATA_INFINITE.match(normalizado(linha))
            if data_encontrada:
                numero, mes, ano = data_encontrada.groups()
                try:
                    dia = date(int(ano), MESES[mes], int(numero)).strftime("%d/%m/%Y")
                except (KeyError, ValueError):
                    dia = ""
                linha = linha[data_encontrada.end():]

            hora = HORA_INFINITE.match(linha)
            if not hora:
                continue
            montante = VALOR_INFINITE.search(linha)
            if not montante or not dia:
                aviso = f"Não foi possível ler todos os campos de um lançamento na página {pagina.number + 1}."
                if aviso not in avisos:
                    avisos.append(aviso)
                if not montante:
                    continue
            descricao = linha[hora.end():montante.start()].strip()
            registros.append((dia, descricao, centavos(montante[1])))

    if not reconhecido:
        raise ValueError("O PDF sem texto não foi reconhecido como extrato InfinitePay.")
    if not registros:
        raise ValueError("Não encontrei lançamentos legíveis no PDF da InfinitePay.")

    conferir_total(declarados, "total de entradas", sum(v for _, _, v in registros if v > 0), avisos)
    conferir_total(declarados, "total de saidas", sum(v for _, _, v in registros if v < 0), avisos)
    return registros, avisos


def total_centavos(registros):
    return sum(valor for _, _, valor in registros)


def reais(valor):
    return f"R$ {valor // 100},{valor % 100:02d}"


def conferir_total(declarados, rotulo, lido, avisos):
    if rotulo not in declarados:
        avisos.append(f"Não foi possível identificar o {rotulo} no PDF.")
    elif lido != declarados[rotulo]:
        avisos.append(
            f"A soma lida diverge do {rotulo} do PDF em {reais(abs(lido - declarados[rotulo]))}."
        )
