# Requerimientos del proyecto — AI Robotix Hackathon (SciAudit AI)
 
> **Propósito de este documento:** servir de entrada a una IA para que elabore el **plan del proyecto**. Resume (1) los requisitos oficiales de la competencia y (2) los requerimientos y la arquitectura propuestos por ChatGPT.
>
> **Aclaración importante sobre tecnologías:** todas las tecnologías mencionadas (Python, PyMuPDF, Gemini, Pydantic, etc.) son **recomendaciones, no decisiones finales**. La IA que planifique puede proponer alternativas mejores si lo justifica (costo, velocidad, robustez, tiempo disponible).
>
> **Frontend:** es **opcional**. Solo se construirá si sobra tiempo una vez que el motor, la CLI y los dossiers estén funcionando.
 
---
 
## 1. Contexto de la competencia
 
- **Competencia:** AI Robotix Hackathon (Kaggle) — https://www.kaggle.com/competitions/ai-robotix-hackathon/overview
- **Reto:** construir un sistema de IA que revise artículos científicos, verifique si la evidencia respalda las afirmaciones principales y produzca un *dossier* de revisión donde **cada hallazgo apunte a su fuente exacta**.
- **Modalidad:** individual (sin equipos).
- **Fecha límite:** 10 de diciembre de 2026, 12:00 AM AST (equivale al final del 9 de diciembre). Quedan ~2 días desde el inicio.
- **Entrega:** un único *Writeup* en Kaggle con repositorio público de GitHub y video.
- **Idioma:** inglés o español (se evalúan por igual).
- **Premios:** 1.º USD 1,000 · 2.º USD 500 · 3.º USD 300.
- **Evaluación:** los jueces ejecutarán el sistema sobre papers **distintos** a los cinco iniciales, de **cualquier campo científico**. El sistema debe ser genérico, no a medida de los cinco papers de ejemplo.
 
---
 
## 2. Qué debe hacer el sistema (requisitos obligatorios)
 
1. **Revisar cada paper:** contrastar métodos, resultados, figuras, tablas y suplementos con las afirmaciones principales.
2. **Verificar datos y código:** cuando haya tablas de datos o código, comprobar si respaldan o reproducen los resultados reportados.
3. **Trazar cada hallazgo:** citar el ID del paper y la ubicación exacta (sección, página, figura, tabla, o archivo y línea) para toda afirmación hecha en la revisión.
4. **Generar un dossier por paper** y, al final, un **resumen de la colección**.
 
### 2.1 Estructura del dossier (uno por paper)
 
| Sección | Contenido |
|---|---|
| Summary | Qué afirma el paper, **máximo 150 palabras** |
| Main claims | Afirmaciones clave, numeradas |
| Evidence check | Por cada afirmación: veredicto **Verified / Contradicted / Cannot be assessed** + citas |
| Data and code check | Qué se verificó, qué falló y qué no se pudo ejecutar |
| Reporting gaps | Problemas **documentados** separados de **información faltante** |
| Questions for the authors | Preguntas a los autores |
| Recommendation | **Accept / Minor revision / Major revision / Reject** + nivel de confianza |
 
### 2.2 Resumen de la colección
 
Tras completar todos los dossiers, resumir:
- Hallazgos que entran en conflicto entre papers.
- Estudios que comparten los mismos datos.
- Qué evidencia adicional se necesita.
 
---
 
## 3. Rúbrica de evaluación (100 puntos)
 
| Criterio | Puntos | Qué implica |
|---|---|---|
| Calidad de la revisión | 30 | Rehacer el análisis cuando sea posible, detectar problemas reales, etiquetar bien cada claim |
| Trazabilidad | 25 | Cada hallazgo cita una ubicación exacta y correcta. **Primer criterio de desempate** |
| Juicio bajo incertidumbre | 10 | Decir "Cannot be assessed" cuando falta evidencia, en vez de adivinar |
| Velocidad | 10 | Menor tiempo de ejecución por paper = más puntos |
| Costo | 10 | Menor costo de cómputo/API por paper = más puntos |
| Reproducibilidad | 10 | Ejecutable con un solo comando o notebook siguiendo el README |
| Claridad del writeup | 5 | Explicación del sistema, decisiones de diseño y un fallo documentado |
 
### Reglas críticas de puntuación
- ⚠️ Una **cita fabricada o evidencia inventada** da **cero** para la afirmación que respalda.
- ⚠️ Si el sistema **no produce revisión** para un paper, ese paper puntúa **cero**.
- Segundo criterio de desempate: calidad de la revisión.
 
---
 
## 4. Entregables
 
1. **Repositorio público en GitHub** con:
   - Código con instrucciones claras de instalación y ejecución.
   - Documento del proyecto (p. ej. README) que explique cómo el sistema lee cada paper, contrasta afirmaciones con datos/figuras/código y escribe cada dossier.
   - **Un fallo documentado:** un caso real donde el sistema se equivocó y por qué.
   - **Detalles de ejecución:** modelos y versiones, proveedores de API externos, tiempo y costo estimados para correr una colección.
2. **Video** (YouTube o Drive, o subido a la galería) que explique qué hace la solución y cómo funciona.
3. **Writeup en Kaggle** (uno solo) con los enlaces anteriores. Los jueces evalúan la versión del repo vinculada al Writeup al cierre.
 
---
 
## 5. Reglas relevantes
 
- **Evidencia permitida:** archivos de cada paper y datasets/código públicos que el paper cite.
- **Prohibido:** buscar revisiones de otros investigadores, réplicas, correcciones externas o retractaciones para decidir qué está bien o mal. (Las correcciones **incluidas en la carpeta** del paper sí forman parte del material.)
- **Modelos externos permitidos** (Gemini, OpenAI, Anthropic, etc.); las API keys deben ir en **variables de entorno**.
- **Código abierto reutilizado:** licencia OSI que no restrinja uso comercial.
- **Datos de la competencia:** no redistribuir; uso limitado a la competición.
- **Integridad:** no modificar manualmente los resultados del sistema para la entrega.
- **Licencia si se gana:** AI Robotix recibe licencia mundial, perpetua, irrevocable, transferible y sublicenciable sobre la submission ganadora y su código fuente.
- **Elegibilidad:** basado en República Dominicana; usar en Kaggle el mismo nombre del formulario oficial. Menores de 18 requieren consentimiento de padre/tutor.
 
---
 
## 6. Principios de diseño propuestos
 
1. **No es un chatbot que lee PDFs y opina.** Es un **sistema de auditoría científica reproducible**, con trazabilidad de evidencias y verificación mediante código.
2. **Trazabilidad como ventaja competitiva.** Cada fragmento extraído conserva sus metadatos (paper, archivo, sección, página, tipo de elemento, id, hoja/fila/columna, línea de código). Cada hallazgo referencia esos metadatos.
3. **El modelo no inventa referencias.** Páginas, tablas y líneas provienen del extractor y son validadas por código determinista.
4. **Cálculos con código, no con el LLM.** Estadística y aritmética se verifican con Python/SciPy u otra herramienta.
5. **Diseñar para papers desconocidos.** Los cinco papers iniciales son material de prueba, no el objetivo.
6. **Honestidad ante la incertidumbre.** Distinguir:
   - *Problema documentado* = inconsistencia demostrable.
   - *Información faltante* = evidencia insuficiente para verificar.
   Ante falta de evidencia → "Cannot be assessed".
7. **Simplicidad.** Pipeline con funciones especializadas y herramientas deterministas, **no** un enjambre de 10–15 agentes. Evitar frameworks pesados de agentes al inicio.
8. **Equilibrio velocidad/costo.** Usar modelos económicos y mínimas llamadas, porque velocidad y costo suman 20 puntos.
9. **Reproducibilidad.** Un solo comando debe procesar una carpeta de papers y producir salida válida.
 
---
 
## 7. Arquitectura propuesta (nombre provisional: SciAudit AI)
 
### 7.1 Flujo general
 
1. **Ingesta universal** — recibe una carpeta con PDF, CSV, XLSX, XLS, RDA/R, código (Python/R), suplementos, correcciones, README.
2. **Inventario y registro de capacidades por archivo** — para cada archivo: formato, capacidades (tabular, multi-hoja, valores estadísticos…), estado (parsed/failed) y si permite ubicar evidencia. Así el sistema sabe qué puede analizar antes de concluir.
3. **Procesamiento de documentos** — texto y estructura del PDF; páginas, secciones, tablas; figuras, leyendas y referencias; indexación de archivos y líneas de código.
4. **Almacén normalizado de evidencia** — cada fragmento con su archivo, página, hoja, fila o línea.
5. **Extracción de afirmaciones** — identificar claims principales, convertirlos en afirmaciones verificables y asociar la evidencia declarada.
6. **Verificación de evidencia**
   - Análisis del paper (métodos, resultados, figuras, tablas).
   - Análisis de datos (estadísticos, cálculos, consistencia).
   - Análisis de código (ejecución y reproducibilidad, de forma controlada/aislada).
   - Contraste cruzado entre claims y evidencias (incluyendo correcciones y suplementos).
7. **Motor de validación (determinista)**
   - Comprobar que los archivos citados existen.
   - Validar que página/tabla/línea/hoja son válidas.
   - Comprobar que el fragmento citado coincide con el documento.
   - Validar el formato de los veredictos.
   - Si una cita no se puede validar, el hallazgo **no** se presenta como confirmado.
8. **Generación de reportes** — un dossier por paper (Markdown + JSON) y un resumen de la colección.
 
### 7.2 Componentes lógicos (pueden ser funciones, no agentes autónomos)
 
| Componente | Responsabilidad | ¿Usa IA? |
|---|---|---|
| Paper Analyst | Extraer y analizar afirmaciones | Sí |
| Evidence Analyst | Encontrar evidencia que respalde o contradiga | Sí |
| Data & Code Auditor | Verificar datos, cálculos y código | Mixto |
| Review Synthesizer | Generar el dossier final | Sí |
| Validation Engine | Comprobar citas, ubicaciones y consistencia | **No** (código convencional) |
 
### 7.3 Ejemplo de metadatos por fragmento
 
```json
{
  "paper_id": "paper_01",
  "source_file": "paper.pdf",
  "section": "Results",
  "page": 8,
  "element_type": "table",
  "element_id": "Table 3",
  "content": "..."
}
```
 
### 7.4 Ejemplo de registro de capacidades por archivo
 
```json
{
  "file": "supplementary_table_02.xlsx",
  "format": "xlsx",
  "capabilities": ["tabular_data", "multi_sheet", "statistical_values"],
  "status": "parsed",
  "evidence_locations": true
}
```
 
### 7.5 Interfaz y salida
 
- **Interfaz inicial:** CLI, p. ej. `python -m sciaudit run ./papers/`
- **Salida:**
```
output/
├── paper_01/
│   ├── dossier.md
│   └── dossier.json
├── paper_02/ ...
└── collection_summary.md
```
- JSON para validación automática; Markdown para lectura humana.
- **Frontend (opcional):** interfaz web para visualizar dossiers y evidencias. Solo si el motor, la validación, la documentación y el video ya están completos. No construirla en las primeras 24 horas.
 
---
 
## 8. Tecnologías recomendadas (NO definitivas)
 
| Función | Recomendación inicial | Notas |
|---|---|---|
| Lenguaje / motor | Python | Alternativas abiertas |
| LLM | Gemini API u otro modelo económico (OpenAI, Anthropic…) | Elegir por costo, velocidad y calidad de salida estructurada |
| PDF | PyMuPDF; pdfplumber para tablas | |
| Datos tabulares | Pandas, NumPy, SciPy | |
| Excel | openpyxl (.xlsx), xlrd (.xls) | El paper 5 incluye un `.xls` antiguo |
| Archivos R (.rda) | pyreadr, o R como dependencia opcional con adaptador | Inspeccionar estructura antes de convertir |
| Esquemas | Pydantic | Validación de salidas estructuradas |
| Pruebas | Pytest | |
| Ejecución de código ajeno | subprocess controlado; Docker para aislamiento | |
| Gráficas | matplotlib (reconstrucción de figuras si es posible) | |
| Búsqueda | Local sobre documentos estructurados | Sin base vectorial inicialmente |
| Agentes | Pipeline directo | Evitar LangChain/LangGraph/CrewAI al inicio |
| Herramienta de desarrollo | OpenCode (propuesta) | SciAudit AI queda como proyecto independiente |
 
---
 
## 9. Estructura de repositorio propuesta
 
```
sciaudit-ai/
├── src/
│   ├── ingestion/        (pdf_parser.py, table_extractor.py, file_inventory.py)
│   ├── analysis/         (claim_extractor.py, evidence_analyzer.py, data_auditor.py, code_auditor.py)
│   ├── verification/     (citation_validator.py, verdict_validator.py)
│   ├── reporting/        (dossier_generator.py, collection_summary.py)
│   ├── models/           (schemas.py)
│   ├── pipeline.py
│   └── cli.py
├── tests/
├── examples/
├── docs/
├── .env.example
├── .gitignore
├── requirements.txt
├── README.md
└── LICENSE
```
 
---
 
## 10. Colección inicial (5 papers, 38 archivos)
 
Material de prueba para desarrollo. **No** hacer el sistema dependiente de sus particularidades.
 
| # | Paper | Contenido | Dificultad principal | Qué probar |
|---|---|---|---|---|
| 01 | Meigs et al. (2008) — predicción de diabetes tipo 2 con puntuación genética | PDF 12 pp., 2 CSV, corrección editorial. Datos individuales de Framingham de acceso controlado | Datos individuales ausentes; corrección editorial | Comparación de cifras publicadas; distinguir lo verificable de lo no reproducible |
| 02 | Cohen et al. (2018) — CancerSEEK, detección de cáncer en sangre | PDF 7 pp., Excel con tablas S1–S11. Scripts R externos, no incluidos | Muchas tablas suplementarias | Consistencia paper ↔ Excel (priorizar S5 y S6) |
| 03 | Strittmatter et al. (1993) — APOE y Alzheimer familiar | PDF 5 pp., 2 CSV (frecuencias por cromosoma; 30 afectados, uno por familia, vs. 91 controles) | Distintos grupos y denominadores | Reproducir frecuencias; no mezclar poblaciones |
| 04 | Parsons et al. (2008) — genómica del glioblastoma | PDF 13 pp., 2 CSV, `.rda` (~1.7 MB), documentación Bioconductor | Datos procesados en formato RDA | Soporte R/Python; análisis estadístico |
| 05 | Mathys et al. (2019) — transcriptómica unicelular en Alzheimer | PDF 24 pp., 8 libros Excel (incl. un `.xls` antiguo), SI, Reporting Summary, corrección de autores | Hojas grandes; corrección que intercambia columnas | Extracción, interpretación y validación de valores |
 
### Hallazgos destacados
- **Meigs:** `correction.pdf` indica que un valor para rs864745 debía ser 4.6 × 10⁻⁵ y que las curvas de la Fig. 1A eran incorrectas en el eje Y. El sistema debe procesar correcciones y no solo el paper principal.
- **Mathys:** la corrección de autores indica que en seis hojas de la Tabla Suplementaria 2 (Ex, In, Ast, Oli, Opc, Mic) se intercambiaron los nombres de las columnas `early.pathology.mean` y `late.pathology.mean` (columnas Y y Z). Los encabezados del archivo proporcionado coinciden con lo descrito. Caso clave: hay que interpretar qué representan los valores, no solo extraerlos.
- **Mathys:** `supplementary_table_08.xls` requiere `xlrd`; el sistema debe soportar `.xls` y `.xlsx`.
- **Strittmatter:** dos archivos con denominadores y poblaciones distintos que no deben compararse como si fueran lo mismo.
 
### Orden de desarrollo propuesto
Empezar con **03 (Strittmatter)** como primer caso end-to-end (pequeño, datos fáciles, comparaciones estadísticas). Luego 01 → 02 → 04 → 05, aumentando la complejidad.
 
---
 
## 11. Plan de trabajo propuesto (por fases)
 
**Fase 1 — Comprender y preparar (7 dic)**
- Examinar los cinco papers e identificar formatos.
- Probar extracción de texto, tablas y páginas.
- Diseñar el esquema JSON del dossier.
- Preparar repositorio y entorno.
 
**Fase 2 — Motor de auditoría (7–8 dic)**
- Extracción de claims, búsqueda de evidencia.
- Comprobaciones matemáticas y estadísticas.
- Análisis de datos y código.
- Validador de citas.
 
**Fase 3 — Pruebas y robustez (8 dic)**
- Correr el sistema en los cinco papers.
- Detectar citas incorrectas y comparar resultados.
- Probar papers sin código o sin datos.
- Documentar un fallo real.
 
**Fase 4 — Entrega (9 dic)**
- Finalizar README; documentar modelos, versiones, costos y tiempos.
- Grabar video.
- Verificar repo público y reproducible.
- Enviar el Writeup **antes** del cierre (no dejarlo para el último minuto).
 
### Lista de implementación (prioridad)
1. Repositorio y entorno Python.
2. Inventario automático de archivos.
3. Extracción PDF con referencias de página.
4. Lectores CSV, XLSX y XLS.
5. Lector de RDA (vía R o librería Python).
6. Modelos Pydantic para claims, evidencias y veredictos.
7. Extracción y verificación de afirmaciones.
8. Validador de citas.
9. Generación de dossiers Markdown y JSON.
10. Pruebas con los cinco papers.
11. *(Opcional)* Frontend.
 
---
 
## 12. Plan de pruebas
 
| Prueba | Resultado esperado |
|---|---|
| Afirmación respaldada por datos | Verified |
| Afirmación contradicha por datos | Contradicted |
| Información insuficiente | Cannot be assessed |
| Referencia inexistente | Rechazada por el validador |
| Paper sin código | Continúa sin fallar |
| Paper sin dataset | Continúa sin fallar |
| PDF con tablas | Extrae referencias y contenido |
| Código que no puede ejecutarse | Documenta el motivo |
| Paper de un campo distinto a los cinco iniciales | Produce un dossier válido |
 
Cada veredicto debe llevar justificación y nivel de confianza (aunque el formato oficial solo exige los tres veredictos).
 
---
 
## 13. Fallo documentado (requisito del writeup)
 
Debe ser un **fallo real**, no inventado. Documentar:
1. Qué esperaba el sistema.
2. Qué produjo realmente.
3. Por qué ocurrió.
4. Cómo se corregiría.
5. Qué limitación persiste.
 
Ejemplos de tipos de fallo: tabla mal interpretada, cifra mal extraída, discrepancia no detectada, ubicación incorrecta, veredicto demasiado seguro, correlación confundida con causalidad.
 
---
 
## 14. Criterios de éxito para el plan
 
El plan que se genere a partir de este documento debe:
- Priorizar **calidad de revisión (30)** y **trazabilidad (25)** por encima de todo.
- Garantizar que **nunca se fabriquen citas** y que **siempre haya un dossier** por paper (aunque sea con "Cannot be assessed").
- Funcionar con **cualquier paper de cualquier campo**, con un solo comando.
- Mantener bajo el **costo y el tiempo** por paper.
- Llegar a la entrega (README, video, fallo documentado, detalles de modelos/costos) con holgura antes del cierre.
- Dejar el **frontend como extra opcional**, solo si el núcleo está completo y probado.
- Tratar toda tecnología listada como **sugerencia reemplazable**.
 