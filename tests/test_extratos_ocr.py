from unittest.mock import patch

import fitz

from extratos_ocr import ler_asaas_imagem, ler_infinitepay_imagem


def test_asaas_reconstroi_coluna_e_verifica_saldos():
    palavras = [
        (40, 40, "Saldo inicial"), (510, 40, "R$ 0,00"),
        (40, 60, "Saldo final"), (510, 60, "R$ 90,00"),
        (38, 110, "01/11/2026"), (155, 104, "Cobrança recebida - fatura"),
        (155, 114, "Descrição em duas linhas"),
        (38, 140, "02/11/2026"), (155, 140, "Tarifa"),
    ]
    valores = [(510, 110, "R$ 100,00"), (510, 140, "0$ -10,00")]
    with fitz.open() as documento:
        documento.new_page()
        with patch("extratos_ocr.reconhecer", side_effect=[palavras, valores]):
            registros, avisos = ler_asaas_imagem(documento)
    assert not avisos
    assert [linha[2] for linha in registros] == [10000, -1000]
    assert "Descrição em duas linhas" in registros[0][1]


def test_asaas_mantem_linhas_legiveis_para_revisao_quando_uma_falta():
    palavras = [
        (40, 40, "Saldo inicial"), (510, 40, "R$ 0,00"),
        (40, 60, "Saldo final"), (510, 60, "R$ 90,00"),
        (38, 110, "01/11/2026"), (155, 110, "Cobrança recebida"),
        (38, 140, "02/11/2026"), (155, 140, "Tarifa"),
    ]
    with fitz.open() as documento:
        documento.new_page()
        with patch("extratos_ocr.reconhecer", side_effect=[palavras, [(510, 110, "R$ 100,00")]]):
            registros, avisos = ler_asaas_imagem(documento)
    assert len(registros) == 1
    assert any("páginas 1" in aviso for aviso in avisos)
    assert any("R$ 10,00" in aviso for aviso in avisos)


def test_infinitepay_confere_entradas_e_saidas_sem_contar_saldos():
    linhas = [
        "InfinitePay",
        "R$ 0,00 Total de entradas + 100,00",
        "Total de saídas - 30,00",
        "01 Nov, 2026 10:00 Depósito de vendas +100,00",
        "11:00 Pix enviado -30,00",
        "Saldo do dia + 70,00",
    ]
    with fitz.open() as documento:
        documento.new_page()
        with patch("extratos_ocr.reconhecer", return_value=linhas):
            registros, avisos = ler_infinitepay_imagem(documento)
    assert not avisos
    assert [(data, valor) for data, _, valor in registros] == [
        ("01/11/2026", 10000), ("01/11/2026", -3000),
    ]


def test_infinitepay_informa_entrada_divergente():
    linhas = [
        "InfinitePay", "Total de entradas + 125,00", "Total de saídas - 0,00",
        "01 Nov, 2026 10:00 Depósito de vendas +100,00",
    ]
    with fitz.open() as documento:
        documento.new_page()
        with patch("extratos_ocr.reconhecer", return_value=linhas):
            registros, avisos = ler_infinitepay_imagem(documento)
    assert len(registros) == 1
    assert any("R$ 25,00" in aviso for aviso in avisos)
