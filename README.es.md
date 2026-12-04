# n8n-flujos-ia — Flujos n8n gobernados alrededor de dos servicios de IA

🇬🇧 Documentación completa en inglés: [README.md](README.md)

Cuatro flujos de n8n importables (más un manejador de errores) que envuelven dos repos anteriores, [facturas-chile](https://github.com/crisvd/facturas-chile) y [agente-soporte-hitl](https://github.com/crisvd/agente-soporte-hitl). Las reglas de negocio siguen en esos repos. Los flujos agregan lo que debe agregar un orquestador:

- **Autenticación** en cada webhook, con clave de 16+ caracteres comparada en tiempo constante. Sin clave válida no se llega al servicio.
- **Validación de entrada** antes de llamar a nada.
- **Reintentos con tiempo límite**, e **idempotencia**: si un reintento llega tras un corte, no se crea un segundo ticket ni se marca como duplicada una factura legítima.
- **Humano en el circuito de verdad**: el flujo de aprobación no decide quién puede aprobar; lo decide el servicio de soporte según el rol (un agente no aprueba un ticket escalado: `403`).
- **Errores visibles**: cualquier falla dispara un flujo de alerta que informa qué flujo y qué nodo falló, **sin enviar el contenido** de la factura o del ticket.
- **Informe diario de solo lectura** con métricas, cola de revisión y SLA.

## Cómo probarlo (gratis, local)

```bash
cp .env.example .env     # cambia las tres claves
docker compose up -d --build
python tests/e2e.py --chaos   # 24 verificaciones contra n8n real
```

## Qué demuestra

Un flujo "no-code" que llama a IA es fácil de hacer y fácil de hacer mal. Este pack muestra la versión de producción: seguridad, reintentos sin duplicar, alertas sin datos personales, roles verificados en el servicio y pruebas de extremo a extremo, incluida la caída del servicio y su recuperación.

## Límites honestos

No hay LLM en los flujos (la IA está en los repos); el "envío" es una bandeja de salida simulada; el puente es de una sola instancia; la clave compartida del webhook sirve para un piloto, no para producción.

Más detalle: [API](docs/API.md) · [Arquitectura](docs/architecture.md) · [Configuración](docs/CONFIGURATION.md) · [Errores comunes](docs/TROUBLESHOOTING.md) · [Preguntas de empresas](docs/enterprise-qa.md)
