# Traductor en Tiempo Real con RAG + Groq

Proyecto para:

1. Recibir texto en vivo desde Chrome (extension local).
2. Buscar contexto relevante en tu base documental (RAG local).
3. Sugerir respuestas en ingles con Groq.
4. Opcional: escribir texto en el cursor activo (`--livecursor`).

## Arquitectura actual

- Fuente de texto por extension: `Chrome Text Bridge` (HTTP local).
- Fuente de texto opcional: OCR de una region de pantalla (`--capture-source screen_ocr`).
- No usa STT/audio local por defecto.

La extension de Chrome envia lineas detectadas (captions/transcript visibles en paginas) al endpoint local:

- `http://127.0.0.1:8765/caption`
- Puedes apagar/encender envio haciendo click en el icono de la extension (badge `ON/OFF`).

## Requisitos

1. Python 3.11+.
2. API key de Groq.
3. Google Chrome.
4. Para el selector visual OCR en Linux: `python3-tk`.

## Instalacion

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

## 1) Base de conocimiento

Coloca archivos en `knowledge_base/`:

- `.txt`
- `.md`
- `.pdf`
- `.docx`

Construye indice:

```powershell
python scripts/build_index.py
```

## 2) Instalar extension de Chrome

La extension esta en `chrome_extension/`.

1. Abre `chrome://extensions`.
2. Activa `Developer mode`.
3. Click en `Load unpacked`.
4. Selecciona la carpeta `chrome_extension`.

Referencia adicional: `chrome_extension/README.md`.

## 3) Ejecutar asistente

Calibrar y guardar la region OCR de captions:

```powershell
python scripts/run_realtime.py --select
```

Modo normal realtime con RAG + Groq:

```powershell
python scripts/run_realtime.py --style professional
```

Modo `--live`:

```powershell
python scripts/run_realtime.py --style professional --live
```

Muestra solo las respuestas sugeridas. Presiona `Enter` para revelar la ultima sugerencia calculada.

Modo `--transcript`:

```powershell
python scripts/run_realtime.py --transcript
```

Resume con LLM el ultimo contexto OCR y lo va dejando en el portapapeles.
Cuando haces `Ctrl + V`, pegas el contenido actual, el portapapeles se vacia y queda listo para llenarse con el siguiente resumen.
Espera 5 segundos antes de comenzar y usa un backend OCR mas liviano para bajar RAM.

## Variables `.env`

```dotenv
GROQ_API_KEY=tu_api_key
GROQ_MODEL=llama-3.1-8b-instant
GROQ_TEMPERATURE=0.34
GROQ_MAX_TOKENS=620
REPLY_MIN_WORDS=24
REPLY_MAX_WORDS=58
GROQ_MAX_CHUNKS_IN_PROMPT=8
GROQ_MAX_CHARS_PER_CHUNK=1400

CHROME_BRIDGE_HOST=127.0.0.1
CHROME_BRIDGE_PORT=8765
CHROME_BRIDGE_PATH=/caption
CHROME_BRIDGE_HEALTH_PATH=/health
CHROME_BRIDGE_TOKEN=
CHROME_BRIDGE_MIN_CHARS=8
CHROME_BRIDGE_DUPLICATE_RATIO=0.93

KNOWLEDGE_BASE_DIR=knowledge_base
RAG_INDEX_DIR=data/index
EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
TOP_K=4
RAG_NEIGHBOR_WINDOW=1
RAG_MAX_RESULTS=10
CHUNK_SIZE_WORDS=260
CHUNK_OVERLAP_WORDS=60

SUGGESTION_INTERVAL_SEC=1.8
CONTEXT_WINDOW_CHARS=1400
MIN_QUERY_CHARS=25
```

## Alcance de "cualquier ventana de Chrome"

La extension corre en `<all_urls>`, por lo que aplica a cualquier pestaña/pagina web normal de Chrome.  
No cubre paginas restringidas de Chrome como `chrome://...`.

## Limitacion importante: "Subtitulado instantaneo" de Chrome

El subtitulado instantaneo de accesibilidad de Chrome se renderiza como UI del navegador,
no como DOM de la pagina web. Por esa razon, una extension de contenido no puede leer
ese texto directamente.

Opciones en este proyecto:

- Flujo principal: OCR de region de pantalla sobre la zona donde aparece el subtitulado.
- Compatibilidad heredada: el bridge de Chrome sigue existiendo internamente para captions/transcripts visibles en el DOM.

## Comandos utiles

Detener proceso en cualquier modo:

```powershell
Ctrl + C
```

## Flujo recomendado para captions por OCR

1. `python scripts/run_realtime.py --select`
2. `python scripts/run_realtime.py --style professional`
3. Si solo quieres ver sugerencias a demanda: `python scripts/run_realtime.py --style professional --live`
4. Si quieres escribir el transcript directo en el cursor: `python scripts/run_realtime.py --transcript`
