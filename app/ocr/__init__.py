"""OCR Fiscal Inteligente: leitura de notinhas fotografadas (cupons, NFC-e, comprovantes).

    imagem.py   carregar JPG/PNG/PDF, orientação, inclinação, iluminação, contraste, qualidade
    motor.py    motor de OCR (Tesseract local; interface para serviço de visão no futuro)
    qrcode.py   QR Code da NFC-e -> chave de acesso
    leitor.py   texto -> cabeçalho, itens e totais
    pipeline.py junta tudo: fotos de UMA notinha -> ResultadoOCR
"""
