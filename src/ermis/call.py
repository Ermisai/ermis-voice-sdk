"""Canal de controle de uma sessão: eventos chegando, comandos saindo."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, replace
from typing import Any

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from .errors import ConnectionClosedError, ErmisError, InvalidRequestError, from_close_code
from .events import (
    Audio,
    BargeIn,
    Decision,
    ErrorEvent,
    Event,
    SessionEnded,
    SlotResult,
    SpeakDone,
    Transcript,
    parse_event,
)
from .options import SpeakingStyle
from .speech_text import normalize_for_speech


@dataclass(frozen=True)
class CustomIntent:
    """Uma intenção do seu negócio: em ``sessions.create(custom_intents=...)`` ou ``Call.decide()``."""

    key: str
    label: str
    description: str = ""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


_END = object()


@dataclass(frozen=True)
class Question:
    """Uma pergunta feita com ``Call.ask()``."""

    id: str
    text: str
    value: asyncio.Future[SlotResult] | None = None
    """Com ``slot``: o valor da resposta (``await question.value``)."""


class Call:
    """Uma ligação em andamento, vista pelo seu backend.

    Itere para receber eventos e use os métodos para mandar o agente agir::

        async with ermis.connect(session) as call:
            async for event in call:
                if isinstance(event, SessionStarted):
                    await call.speak("Olá! Como posso ajudar?", calibrate=True)

    A iteração termina depois de ``SessionEnded``. Se o canal fechar com erro,
    a iteração levanta a exceção correspondente (``InsufficientCreditsError``…).

    Respostas a ``decide()`` e ``extract_slot()`` são entregues como retorno
    desses métodos e não aparecem na iteração.
    """

    def __init__(self, ws: ClientConnection, *, normalize_text: bool = True) -> None:
        self._ws = ws
        self.normalize_text = normalize_text
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._speaking: dict[str, asyncio.Future[bool]] = {}
        self._texts: dict[str, str] = {}  # texto de cada fala, para Decision.text
        self._reader: asyncio.Task[None] | None = None
        self.session_id: str | None = None
        self.ended: SessionEnded | None = None

    # ciclo de vida

    def _start(self) -> None:
        self._reader = asyncio.create_task(self._read())

    async def close(self) -> None:
        """Fecha o canal de controle. Não encerra a sessão: para isso use ``end()``."""
        await self._ws.close()
        if self._reader:
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader

    async def __aenter__(self) -> Call:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # eventos

    def __aiter__(self) -> AsyncIterator[Event]:
        return self

    async def __anext__(self) -> Event:
        item = await self._events.get()
        if item is _END:
            self._events.put_nowait(_END)  # iterações seguintes também terminam
            raise StopAsyncIteration
        if isinstance(item, BaseException):
            self._events.put_nowait(_END)
            raise item
        return item

    async def _read(self) -> None:
        error: ErmisError | None = None
        try:
            async for raw in self._ws:
                if isinstance(raw, bytes):
                    self._events.put_nowait(Audio("audio", {}, data=raw))
                    continue
                event = parse_event(json.loads(raw))
                if isinstance(event, Transcript):
                    self._texts[event.utterance_id] = event.text
                elif isinstance(event, Decision) and event.utterance_id and not event.text:
                    # A Decision chega sem o texto; o Call junta o da Transcript da mesma fala
                    event = replace(event, text=self._texts.get(event.utterance_id, ""))
                if self._route(event):
                    continue
                self._events.put_nowait(event)
                if isinstance(event, SessionEnded):
                    self.ended = event
                    break
        except ConnectionClosed as exc:
            if self.ended is None:
                rcvd = exc.rcvd
                error = from_close_code(rcvd.code if rcvd else None, rcvd.reason if rcvd else "")
        finally:
            if self.ended is None and error is None:
                error = ConnectionClosedError("canal de controle fechado antes de session.ended")
            self._fail_pending(error or ConnectionClosedError("sessão encerrada"))
            if error is not None and self.ended is None:
                self._events.put_nowait(error)
            self._events.put_nowait(_END)

    def _route(self, event: Event) -> bool:
        """Entrega respostas a quem está esperando. Devolve True se o evento foi consumido."""
        if isinstance(event, Decision | SlotResult) and event.id in self._pending:
            fut = self._pending.pop(event.id)
            if not fut.done():
                fut.set_result(event)
            return True
        if isinstance(event, ErrorEvent):
            req_id = event.raw.get("id")
            if req_id in self._pending:
                fut = self._pending.pop(req_id)
                if not fut.done():
                    fut.set_exception(InvalidRequestError(event.message or "comando inválido", code=event.code))
                return True
        if isinstance(event, SpeakDone | BargeIn) and event.id in self._speaking:
            fut = self._speaking.pop(event.id)
            if not fut.done():
                fut.set_result(isinstance(event, SpeakDone))
        if event.type == "session.started":
            self.session_id = event.raw.get("session_id")
        return False

    def _fail_pending(self, error: ErmisError) -> None:
        for fut in [*self._pending.values(), *self._speaking.values()]:
            if not fut.done():
                fut.set_exception(error)
        self._pending.clear()
        self._speaking.clear()

    # comandos

    async def send(self, message: dict[str, Any]) -> None:
        """Envia uma mensagem crua do protocolo. Prefira os métodos abaixo."""
        await self._ws.send(json.dumps(message, ensure_ascii=False))

    async def speak(
        self,
        text: str,
        *,
        id: str | None = None,
        voice: str | None = None,
        allow_barge_in: bool | None = None,
        calibrate: bool | None = None,
        normalize: bool | None = None,
        check: bool | None = None,
        style: SpeakingStyle | None = None,
    ) -> str:
        """O agente fala ``text``. Devolve o ``id`` da fala na hora, sem esperar o áudio terminar.

        - ``calibrate=True`` na saudação: a Ermis mede o ruído de fundo enquanto o cliente escuta.
        - ``allow_barge_in=False`` para avisos que não podem ser interrompidos.
        - ``normalize``: escreve o texto do jeito que se fala ("R$ 49,90" -> "quarenta e nove reais e noventa
          centavos"); padrão do ``connect(..., normalize_text=True)``.
        - ``check=False``: com os guardrails da fala do agente ligados (``guardrails={"agent": ...}``), esta fala não
          é checada (uma frase fixa do roteiro, que você já sabe que está certa).
        - ``style``: o tom desta fala, ``"neutral"``, ``"calm"``, ``"empathetic"`` ou ``"cheerful"``; vence o
          automático do ``speaking_style``. Use ``"neutral"`` em textos legais e na leitura de dados.
        """
        if self.normalize_text if normalize is None else normalize:
            text = normalize_for_speech(text)
        speak_id = id or _new_id("r")
        msg: dict[str, Any] = {"type": "speak", "id": speak_id, "text": text}
        for key, value in (
            ("voice", voice),
            ("allow_barge_in", allow_barge_in),
            ("calibrate", calibrate),
            ("check", check),
            ("style", style),
        ):
            if value is not None:
                msg[key] = value
        await self.send(msg)
        return speak_id

    async def say(self, text: str, **options: Any) -> bool:
        """Como ``speak()``, mas espera a fala acabar.

        Devolve ``True`` se o agente falou tudo e ``False`` se o cliente interrompeu.
        """
        speak_id = options.pop("id", None) or _new_id("r")
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._speaking[speak_id] = done
        await self.speak(text, id=speak_id, **options)
        return await done

    async def interrupt(self) -> None:
        """Para a fala atual do agente."""
        await self.send({"type": "interrupt"})

    async def decide(
        self,
        text: str,
        *,
        custom_intents: list[CustomIntent | dict[str, Any]] | None = None,
        timeout: float = 10.0,
    ) -> Decision:
        """Pede uma decisão sobre ``text``, opcionalmente com intenções do seu negócio.

        Com ``auto_decide`` ligado você já recebe ``Decision`` para cada fala; use
        este método quando precisar das suas intenções (``custom_intent``).
        """
        msg: dict[str, Any] = {"type": "decide", "text": text}
        if custom_intents:
            msg["custom_intents"] = [asdict(i) if isinstance(i, CustomIntent) else i for i in custom_intents]
        return await self._request("d", msg, timeout)

    async def extract_slot(
        self,
        text: str,
        name: str,
        type: str = "text",
        *,
        description: str | None = None,
        timeout: float = 10.0,
    ) -> SlotResult:
        """Extrai um dado de ``text``: ``email``, ``phone``, ``cpf``, ``date``, ``name``…"""
        slot: dict[str, Any] = {"name": name, "type": type}
        if description:
            slot["description"] = description
        return await self._request("s", {"type": "extract_slot", "text": text, "slot": slot}, timeout)

    async def thinking(self, message: str | None = None, *, timeout_ms: int | None = None) -> None:
        """Avisa que a resposta vai demorar: o agente fala ``message`` agora e espera até ``timeout_ms``."""
        msg: dict[str, Any] = {"type": "thinking"}
        if message is not None:
            msg["message"] = message
        if timeout_ms is not None:
            msg["timeout_ms"] = timeout_ms
        await self.send(msg)

    async def set_vocabulary(self, vocabulary: list[str]) -> None:
        """Troca o vocabulário das próximas falas (``[]`` desliga)."""
        await self.send({"type": "set_vocabulary", "vocabulary": list(vocabulary)})

    async def set_custom_intents(self, custom_intents: list[CustomIntent | dict[str, Any]]) -> None:
        """Troca as intenções avaliadas nas próximas decisões automáticas (``[]`` desliga)."""
        await self.send(
            {
                "type": "set_custom_intents",
                "custom_intents": [asdict(i) if isinstance(i, CustomIntent) else i for i in custom_intents],
            }
        )

    async def done_processing(self) -> None:
        """Você decidiu não responder esta fala. O agente volta a ouvir."""
        await self.send({"type": "done_processing"})

    async def end(self) -> None:
        """Encerra a sessão. A cobrança para quando ``SessionEnded`` chegar."""
        await self.send({"type": "end"})

    # transporte "websocket": o áudio passa pelo mesmo socket

    async def dtmf(self, digit: str) -> None:
        """Uma tecla que o cliente digitou ("0"–"9", "*", "#"), quando a sua telefonia a recebe (no Twilio a Ermis já
        recebe direto). Chega como evento ``Dtmf`` e preenche um ``expect_slot(..., dtmf=True)``. Motor 0.5.1."""
        await self.send({"type": "dtmf", "digit": digit})

    async def send_audio(self, frame: bytes) -> None:
        """Envia 20 ms de áudio μ-law 8 kHz (160 bytes). Só no transporte ``websocket``."""
        await self._ws.send(frame)

    async def playback_finished(self, speak_id: str) -> None:
        """Avisa que o áudio de ``speak_id`` terminou de tocar do seu lado. Só no transporte ``websocket``."""
        await self.send({"type": "playback_finished", "id": speak_id})

    async def ask(
        self,
        text: str,
        *,
        choices: list[CustomIntent | dict[str, Any]] | None = None,
        precise: bool = False,
        slot: tuple[str, str] | dict[str, Any] | None = None,
        **options: Any,
    ) -> Question:
        """Faz uma pergunta: fala ``text`` e ela vira a pergunta atual da ligação.

        Com o ``guard`` da sessão, a Ermis repete essa pergunta depois de uma fala confusa, de uma divagação
        ou de um assunto fora do tema. ``choices``: as respostas esperadas (``CustomIntent(key, label,
        description)``); a ``Decision`` da resposta traz ``choice``, mesmo com a fala mal transcrita ou dita
        de outro jeito. ``precise``: a resposta sai do reconhecimento de maior precisão. ``slot``: o dado da
        resposta, como em ``expect_slot`` (``("endereco", "address")``); o valor chega em ``Question.value``. Num
        dicionário, as opções do ``expect_slot`` do motor 0.5.1 também valem (``{"name": "cpf", "type": "cpf",
        "dtmf": True, "patience": "long"}``).
        """
        if self.ended is not None:
            raise ConnectionClosedError("a sessão já terminou")
        if self.normalize_text if options.pop("normalize", None) is None else options["normalize"]:
            text = normalize_for_speech(text)
        ask_id = options.pop("id", None) or _new_id("q")
        msg: dict[str, Any] = {"type": "ask", "id": ask_id, "text": text}
        for key, value in options.items():
            if value is not None:
                msg[key] = value
        if choices:
            msg["choices"] = [asdict(c) if isinstance(c, CustomIntent) else c for c in choices]
        if precise:
            msg["precise"] = True
        value: asyncio.Future[SlotResult] | None = None
        if slot:
            name, kind = (slot["name"], slot.get("type", "text")) if isinstance(slot, dict) else slot
            msg["slot"] = {**(slot if isinstance(slot, dict) else {}), "name": name, "type": kind}
            value = asyncio.get_running_loop().create_future()
            self._pending[ask_id] = value  # the slot of the answer comes with the id of the question
        await self.send(msg)
        return Question(ask_id, text, value)

    async def expect_precise(self) -> None:
        """A próxima resposta precisa ser exata (um item do cardápio, um tamanho, uma quantidade).

        A ``Transcript`` e a ``Decision`` dessa fala saem do reconhecimento de maior precisão: leva alguns
        décimos de segundo a mais, só nessa fala. Chame logo depois do ``speak`` da pergunta. Para um dado
        que pode chegar depois (endereço, e-mail), prefira ``expect_slot()``, que não atrasa a conversa.
        """
        await self.send({"type": "expect_precise"})

    async def expect_slot(
        self,
        name: str,
        type: str = "text",
        *,
        description: str | None = None,
        patience: str | None = None,
        validate: bool | None = None,
        on_invalid: str | None = None,
        confirm: bool | str | None = None,
        confirm_listen: str | None = None,
        backchannel: bool | None = None,
        dtmf: bool | None = None,
        fresh: bool | None = None,
    ) -> asyncio.Future[SlotResult]:
        """Avisa que a próxima resposta do cliente traz um dado (endereço, e-mail, CPF...).

        A Ermis lê essa resposta também com o reconhecimento de maior precisão, em segundo plano, e o valor
        chega no ``Future`` devolvido (``await`` quando precisar dele). A conversa segue no ritmo normal:
        ``Transcript`` e ``Decision`` dessa fala chegam como sempre, e ``TranscriptRevised`` se a leitura
        precisa mudou o texto::

            await call.speak("Pra qual endereço eu mando?")
            endereco = await call.expect_slot("endereco", "address")
            ...
            # na Decision da resposta:
            resultado = await endereco

        Motor 0.5.1: a Ermis colhe o dado até ele estar pronto e manda um só ``SlotResult``; as ``Decision`` no
        caminho vêm com ``handled`` e ``raw["slot_pending"]``: espere o ``Future`` em vez de responder. Opções (todas
        com o padrão da Ermis quando ``None``; o custo de latência de cada uma está em ``docs/latencia-acuracia.md``):

        - ``patience``: ``"default"`` (não corta enquanto o valor está incompleto; CPF/CNPJ/CEP/telefone sem custo,
          mais rápidos; e-mail +0,05 s; nome, endereço e texto com o ``end_of_turn`` da sessão), ``"long"`` (2 s em
          toda pausa: **+1,5 s por resposta** de nome ou endereço, para quem soletra devagar) ou ``"off"`` (o
          ``end_of_turn`` da sessão em qualquer tipo; o telefone ditado em partes é pedido de novo o dobro);
        - ``validate``: ``True`` onde há validador (cpf, cnpj, phone, cep, email, date); ``False`` aceita o valor lido;
        - ``on_invalid``: ``"ask_again"`` (a Ermis pede de novo o que não valida e o resto que faltou; +1 turno só
          nesses casos) ou ``"notify"`` (o ``SlotResult`` vem ``failed`` e você pede);
        - ``confirm``: ``"all"``/``True`` (padrão) lê de volta nome, endereço e o dado com dúvida e entende o sim/não
          (+1 turno, 3 a 5 s, nesses dados); ``"uncertain"`` só o dado com dúvida (menos leituras, mas o nome aceito
          errado foi de 10% para 22% na bateria); ``False`` nenhum; ``raw["confirmed"]`` diz se o cliente confirmou;
        - ``confirm_listen``: ``"sensitive"`` (padrão) ouve o "Isso." curto depois da leitura de volta numa linha com
          ruído (ligações com "Você ainda está aí?" 30% → 22%, sem latência); ``"normal"``;
        - ``backchannel``: ``True`` diz "uhum" baixinho nas pausas do ditado incompleto (sem latência);
        - ``dtmf``: ``True`` aceita o dado digitado no teclado (``raw["source"] == "dtmf"``);
        - ``fresh``: ``True`` esquece o que respostas anteriores disseram do dado.

        Quando o dado não sai, o ``SlotResult`` vem com ``failed`` e ``reason`` (``SLOT_FAILURE_REASONS``), ``heard``
        e ``attempts``. A Ermis não encerra nem transfere por isso: ofereça o teclado, transfira ou siga sem o dado.
        """
        if self.ended is not None:
            raise ConnectionClosedError("a sessão já terminou")
        slot: dict[str, Any] = {"name": name, "type": type}
        if description:
            slot["description"] = description
        options = {"patience": patience, "validate": validate, "on_invalid": on_invalid, "confirm": confirm,
                   "confirm_listen": confirm_listen, "backchannel": backchannel, "dtmf": dtmf, "fresh": fresh}  # fmt: skip
        slot.update({k: v for k, v in options.items() if v is not None})
        req_id = _new_id("e")
        fut: asyncio.Future[SlotResult] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        await self.send({"type": "expect_slot", "id": req_id, "slot": slot})
        return fut

    async def _request(self, prefix: str, msg: dict[str, Any], timeout: float) -> Any:
        if self.ended is not None:
            raise ConnectionClosedError("a sessão já terminou")
        req_id = _new_id(prefix)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            await self.send({**msg, "id": req_id})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(req_id, None)
