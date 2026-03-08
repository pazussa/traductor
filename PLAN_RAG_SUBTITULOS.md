# Plan Tecnico: Subtitulos en Vivo -> RAG -> Sugerencias en Ingles

Fecha: 2026-03-07

## 1) Objetivo

Construir un sistema local que:

1. Capture en vivo el texto de subtitulos de Chrome (Live Caption / Live Translate).
2. Use tu base de conocimiento (documentos propios) en un pipeline RAG.
3. Genere sugerencias de respuesta en ingles en tiempo real.

## 2) Es factible gratis?

Si, para un MVP es **factible gratis**.

Condiciones:

1. Captura de subtitulos: local (sin costo).
2. Embeddings: modelo local open-source (sin costo).
3. Vector DB: FAISS o Chroma local (sin costo).
4. LLM: Groq Free plan (sin costo monetario, con limites de uso).

Limite principal del enfoque gratis:

1. Cuotas/rate limits de Groq Free.
2. Si superas cuota o quieres 100% sin nube, debes pasar a un LLM local (mas lento en hardware modesto).

## 3) Arquitectura recomendada (MVP)

1. **Ingesta en vivo**
   - Captura del area de pantalla donde aparece la burbuja de Live Caption.
   - OCR en tiempo real para convertir subtitulos visibles a texto.
2. **Normalizacion**
   - Limpieza de texto, deduplicacion y ventana de contexto reciente.
3. **RAG**
   - Ingesta de tus archivos (PDF, DOCX, TXT, MD).
   - Chunking + embeddings locales.
   - Recuperacion top-k de fragmentos relevantes.
4. **Generacion**
   - Prompt con: texto reciente + fragmentos recuperados + tono de respuesta.
   - Llamada a Groq (modelo de chat) para sugerir 2-3 respuestas en ingles.
5. **UI**
   - Panel simple (Streamlit) con:
     - subtitulo en vivo,
     - contexto recuperado,
     - respuestas sugeridas.

## 4) Paso a paso tecnico

## Paso 0 - Base del proyecto

1. Crear entorno Python 3.11+.
2. Instalar librerias:
   - `fastapi` (backend API)
   - `streamlit` (UI local)
   - `mss`, `opencv-python`, `pytesseract` (captura + OCR)
   - `sentence-transformers`, `faiss-cpu` o `chromadb` (RAG local)
   - `langchain` o implementacion propia ligera
   - `groq` o cliente OpenAI-compatible
3. Definir estructura:
   - `src/capture/`
   - `src/rag/`
   - `src/llm/`
   - `src/ui/`
   - `knowledge_base/`

## Paso 1 - Captura de subtitulos en vivo (Chrome)

1. Permitir que el usuario seleccione el rectangulo de pantalla donde sale la burbuja de subtitulos.
2. Capturar frames cada 200-500 ms.
3. Ejecutar OCR por frame.
4. Aplicar post-procesamiento:
   - quitar ruido OCR,
   - ignorar lineas repetidas,
   - unir segmentos en una cola temporal (ultimos 30-90 segundos).
5. Exponer stream interno: `on_new_caption(text, ts)`.

Nota: este enfoque depende del layout visual de Chrome. Es el camino mas directo para cumplir "tomar esos subtitulos en vivo".

## Paso 2 - Pipeline RAG con tus documentos

1. Ingestar documentos desde `knowledge_base/`.
2. Convertir a texto.
3. Partir en chunks (ej: 500-900 tokens, overlap 80-120).
4. Generar embeddings locales (ej: `BAAI/bge-small-en-v1.5`).
5. Indexar en FAISS/Chroma.
6. Guardar indice en disco para no re-embeder cada vez.

## Paso 3 - Motor de recuperacion

1. Cada nuevo bloque de subtitulo se transforma en query.
2. Recuperar top-k chunks relevantes (ej: k=4).
3. Aplicar reranking simple:
   - prioridad por similitud,
   - recencia del dialogo,
   - filtros por tema.

## Paso 4 - Generacion de sugerencias en ingles

1. Plantilla de prompt:
   - rol (asistente de respuestas),
   - subtitulo/contexto reciente,
   - conocimiento recuperado,
   - formato de salida (2-3 opciones cortas, tono profesional/amigable).
2. Llamar Groq con modelo rapido.
3. Mostrar salida con:
   - opcion 1, 2, 3,
   - breve razon de cada opcion,
   - nivel de confianza.

## Paso 5 - UI en tiempo real

1. Vista A: subtitulos capturados (stream).
2. Vista B: fragmentos RAG recuperados.
3. Vista C: respuestas sugeridas en ingles.
4. Botones:
   - copiar respuesta,
   - regenerar,
   - cambiar tono (formal/casual/conciso).

## Paso 6 - Calidad, latencia y seguridad

1. Latencia objetivo total: 1.5-4 s por ciclo.
2. Logs locales (sin guardar audio crudo por defecto).
3. Opcion de anonimizar entidades en texto antes de enviar al LLM.
4. Modo "solo local" opcional para datos sensibles (LLM local).

## 5) Riesgos reales y mitigacion

1. **OCR inestable por cambios visuales**
   - Mitigacion: selector de region reajustable + filtros de imagen.
2. **Cuotas Groq Free**
   - Mitigacion: cache de respuestas, prompts mas cortos, fallback local.
3. **Errores de traduccion del subtitulo**
   - Mitigacion: pedir respuestas en ingles simple + permitir editar antes de copiar.
4. **Privacidad**
   - Mitigacion: enviar solo texto minimo necesario al LLM.

## 6) Alternativa mas robusta (si luego quieres mejorar)

En vez de OCR del subtitulo visual:

1. Capturar audio del tab con extension (`chrome.tabCapture`).
2. Transcribir local con `faster-whisper`.
3. Mantener el mismo RAG y la misma UI.

Ventaja: menor fragilidad que OCR. Desventaja: mayor complejidad inicial.

## 7) Plan de ejecucion sugerido (7 dias)

1. Dia 1: scaffolding + captura OCR basica.
2. Dia 2: limpieza de texto + stream en UI.
3. Dia 3: ingesta documental + embeddings + indice.
4. Dia 4: retrieval + prompting.
5. Dia 5: integracion Groq + sugerencias en vivo.
6. Dia 6: hardening (dedupe, cache, errores, logs).
7. Dia 7: pruebas end-to-end con tus documentos reales.

## 8) Conclusion de factibilidad gratis

Para tu caso, **si es viable gratis** construirlo y usarlo en modo MVP.

La arquitectura propuesta minimiza costo porque:

1. Captura, OCR, embeddings e indice corren local.
2. Solo la generacion final usa Groq Free.
3. Puedes migrar a modelo local cuando quieras para costo cero en nube.

## Fuentes usadas (actualizadas)

1. Chrome Help (Live Caption / Live Translate):
   - https://support.google.com/chrome/answer/10538231
2. Groq Billing Plans:
   - https://console.groq.com/settings/billing/plans
3. Groq Rate Limits:
   - https://console.groq.com/docs/rate-limits
4. Groq Pricing:
   - https://groq.com/pricing
5. Chrome Extensions `tabCapture`:
   - https://developer.chrome.com/docs/extensions/reference/api/tabCapture
