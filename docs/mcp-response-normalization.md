# Normalización de respuestas MCP

El catálogo guarda el esquema de entrada. La cardinalidad de la evidencia se
declara en el consumidor, a partir del paso persistido por el planificador.
No se infiere del nombre remoto ni de los parámetros del modelo.

## Contrato de lectura

- Con structuredContent presente se usa ese valor como fuente de evidencia.
  Si es inválido, se rechaza. Los bloques alternativos no se suman a la evidencia.
- Sin esa propiedad se decodifica cada bloque de texto como JSON completo.
  Se rechazan claves duplicadas dentro del texto y colecciones parciales o mixtas.
- Por defecto se acepta un solo documento objeto o array y se conserva la clave
  result. Con collection=True se aceptan cero bloques, un objeto, un array de
  objetos o varios objetos en el orden recibido. No se ordena ni se deduplica.
- Con envelope='result' y collection=True se acepta además un objeto cuya única
  clave result contiene un array. Un objeto con otras claves sigue siendo un registro.
- El consumidor valida identificadores, unicidad y reglas del dominio. La vista
  de contenido libre conserva la redacción y el mensaje alternativo para contenido
  sin texto. Un documento estructurado y su réplica JSON se presentan una sola vez.

El resumen de evidencia se serializa con allow_nan=False, sin truncamiento.
Se rechazan secretos y más de 20 000 caracteres. Siguen vigentes los topes de
1 048 576 bytes en transporte y 262 144 bytes para la salida persistida completa.
Los 200 000 caracteres de la vista auxiliar no amplían estos límites.

## Verificación

Desde la raíz, con las dependencias de desarrollo, pymysql y pytest instalados,
ejecutar `PYTHONPATH=src python -m pytest -q tests/test_mcp_content.py` y luego
`PYTHONPATH=src python -m pytest -q`. El fixture usa cuatro bloques de texto
con objetos sintéticos, precios decimales como cadenas y claves en orden no ascendente.

Después de un despliegue autorizado, verificar la revisión del worker y usar
un flujo de lectura aislado con resultados conocidos. Comprobar que la tarea
termine en COMPLETED, que el resumen persistido se pueda leer como array y que
cantidad, orden e identificadores coincidan. Verificar una herramienta estructurada
y una de texto libre. Revisar códigos y tamaños sin registrar cuerpos ni credenciales.
Detener la validación ante evidencia parcial o duplicada. No reanudar trabajos
fallidos sin revisar primero los pasos ya ejecutados y su idempotencia.
