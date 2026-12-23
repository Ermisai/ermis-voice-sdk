"""Cliente da Ermis Voice API: REST para sessões, uso e saldo; WebSocket para o controle."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any
from xml.sax.saxutils import quoteattr

import httpx
from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import InvalidStatus

from ._version import API_VERSION, USER_AGENT
from .call import Call
from .errors import APIError, AuthenticationError, InvalidRequestError, from_http
from .options import (
    UNSET,
    AudioFormat,
    BargeInOptions,
    ElevenLabsTts,
    EmotionOptions,
    EndOfTurn,
    HttpTts,
    Profile,
    SentimentOptions,
    SpeakingStyleOptions,
    Transport,
    VadOptions,
    WaitingOptions,
    session_body,
)

DEFAULT_BASE_URL = "https://voice-api.live.ermis.ai"
# As rotas de voz da versão deste SDK (v1: a API HTTP; v0.6.0: o motor de voz): o SDK 0.6.0 fala com a Ermis Voice 0.6.0
VOICE_PATH = f"/v1/voice/v{API_VERSION}"


@dataclass(frozen=True)
class Session:
    """Uma sessão de voz recém-criada."""

    session_id: str
    audio_url: str
    """Onde o áudio da ligação se conecta (Twilio, navegador ou o seu WebSocket)."""
    control_url: str
    """Onde o seu backend recebe eventos e manda comandos. Use ``Ermis.connect()``."""
    session_token: str
    """Credencial de uso único para o lado do áudio. Pode ir ao navegador ou ao Twilio; a chave de API não."""
    raw: dict[str, Any] = field(repr=False, compare=False, default_factory=dict)

    def twiml(self) -> str:
        """TwiML que manda o áudio da ligação do Twilio direto para a Ermis (transporte ``twilio``)."""
        return (
            "<Response><Connect>"
            f"<Stream url={quoteattr(self.audio_url)}>"
            f'<Parameter name="session_token" value={quoteattr(self.session_token)} />'
            "</Stream></Connect></Response>"
        )

    def browser_credentials(self) -> dict[str, str]:
        """O que entregar ao navegador no transporte ``browser``. Nunca inclua a chave de API."""
        return {"audio_url": self.audio_url, "session_token": self.session_token}


@dataclass(frozen=True)
class Voice:
    """Uma voz do agente. Use o ``id`` em ``sessions.create(voice=...)``."""

    id: str
    name: str
    gender: str | None = None
    language: str = "pt-BR"
    description: str | None = None
    production: bool = True
    """``False`` para vozes só de teste, que não devem ser usadas com clientes reais."""
    default: bool = False
    """A voz usada quando ``voice`` não é informado."""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Voice:
        return cls(
            id=data["id"],
            name=data.get("name") or data["id"],
            gender=data.get("gender"),
            language=data.get("language") or "pt-BR",
            description=data.get("description"),
            production=data.get("production", True),
            default=data.get("default", False),
        )


class _Voices:
    def __init__(self, client: Ermis) -> None:
        self._client = client

    async def list(self) -> list[Voice]:
        """Vozes disponíveis para a sua conta (``GET /v1/voice/voices``), a padrão primeiro."""
        data = await self._client._request("GET", f"{VOICE_PATH}/voices")
        return [Voice.from_dict(item) for item in data.get("voices", [])]


class _Sessions:
    def __init__(self, client: Ermis) -> None:
        self._client = client

    async def create(
        self,
        *,
        transport: Transport = UNSET,
        audio_format: AudioFormat = UNSET,
        language: str = UNSET,
        voice: str = UNSET,
        auto_decide: bool = UNSET,
        partial_transcripts: bool = UNSET,
        transcription_priority: str = UNSET,
        precise_wait_ms: int = UNSET,
        turn_detection: str = UNSET,
        end_of_turn: EndOfTurn = UNSET,
        ask_again_on_ambiguous_stt: bool | None = UNSET,
        early_turn: dict[str, Any] = UNSET,
        custom_intents: list[Any] = UNSET,
        vocabulary: list[str] = UNSET,
        guard: dict[str, Any] = UNSET,
        vad: VadOptions | dict[str, Any] = UNSET,
        barge_in: BargeInOptions | dict[str, Any] = UNSET,
        waiting: WaitingOptions | dict[str, Any] = UNSET,
        max_duration_s: int = UNSET,
        metadata: dict[str, Any] = UNSET,
        dtmf: bool | None = UNSET,
        echo: dict[str, Any] = UNSET,
        monitoring: bool = UNSET,
        profile: Profile = UNSET,
        hotwords_in_stt: bool | None = UNSET,
        guardrails: dict[str, Any] = UNSET,
        sentiment: SentimentOptions | dict[str, Any] = UNSET,
        emotion: EmotionOptions | dict[str, Any] = UNSET,
        speaking_style: SpeakingStyleOptions | dict[str, Any] = UNSET,
        tts: ElevenLabsTts | HttpTts | dict[str, Any] = UNSET,
    ) -> Session:
        """Cria uma sessão (``POST /v1/voice/sessions``). Campos omitidos usam o padrão da API.

        ``tts``: o seu próprio TTS na chamada (:class:`ElevenLabsTts` ou :class:`HttpTts`); ``voice`` é ignorado.
        A chave vai só na criação e não volta em nenhuma resposta. Latência e qualidade da voz passam a ser as do
        seu provedor.

        ``custom_intents`` (lista de ``CustomIntent``): as intenções do seu negócio. Cada ``Decision``
        automática já traz em ``custom_intent`` a que se aplica, sem chamar ``call.decide()``.

        ``vocabulary`` (lista de palavras): termos do seu negócio (sabores, serviços, produtos). Quando a
        transcrição sai parecida com um deles pelo som ("marquerita"), o texto já chega corrigido.

        ``partial_transcripts``: o texto enquanto o cliente ainda fala (eventos ``TranscriptPartial``), para
        mostrar na tela ou adiantar trabalho. Pode mudar até a ``Transcript`` final.

        ``precise_wait_ms`` (Ermis Voice API 0.4.0): com ``transcription_priority`` ``latency`` ou
        ``local_first``, quanto uma resposta marcada como importante (``precise``, ``slot``) espera a leitura de
        maior precisão, em ms (padrão da API: 0, não espera).

        ``guard``: a Ermis responde sozinha a fala confusa, a divagação e a pergunta fora do tema, com as
        frases do seu negócio, e repete a pergunta atual (a do último ``call.ask``). Ex.:
        ``{"enabled": True, "repeat": "...", "steer": "...", "drift": "...", "off_topic": "...", "give_up": "..."}``.
        ``off_topic`` vazio: as perguntas fora do tema chegam ao seu código (por exemplo, para a sua IA).
        As decisões que a Ermis já respondeu chegam com ``handled``. Transcrição em dúvida (``guidance``
        ``"misheard"``): a Ermis repete a pergunta uma vez; se a resposta vier de novo em dúvida, no motor 0.5.0 ela
        segue para o seu código marcada (``handled`` falso, ``raw["uncertain"]`` e ``raw["uncertain_reasons"]`` com
        ``"misheard_again"``), para você confirmar o dado ou transferir; ``"on_misheard_again": "end"`` no ``guard``
        encerra a ligação (``give_up``), como até o 0.4.9. Sem custo de latência.

        Latência × acurácia: as opções abaixo trocam tempo de resposta por acurácia. Cada uma diz quanto atrasa e
        qual é o padrão (o do motor 0.5.0, a versão de produção).

        ``end_of_turn`` (``"fast"``, ``"balanced"`` ou ``"patient"``; ver :data:`ermis.options.EndOfTurn`): quanto a
        Ermis espera depois que o cliente para de falar. ``"fast"`` responde em 0,43 s, mas trata como fim 42% das
        pausas de quem ia continuar; ``"balanced"`` (padrão no 0.5.0) **adiciona 0,16 s a todo turno** (23% das
        pausas); ``"patient"`` **adiciona 0,37 s a todo turno** (9%). Até o 0.4.9 o padrão era ``"fast"``.

        ``ask_again_on_ambiguous_stt``: quando o reconhecimento leu a fala de dois jeitos parecidos que mudam o
        sentido ("quero calabresa" / "quero cala a breve"), a Ermis pergunta de novo em vez de seguir (a
        ``Decision`` vem com ``guidance`` ``"misheard"`` e, em ``raw``, ``misheard_reason`` ``"stt_ambiguous"`` e
        ``heard_alternatives``); a segunda dúvida seguida segue marcada no 0.5.0 (ver ``guard`` acima). Ela nunca
        age sobre a outra leitura. **Adiciona latência**: +5 a +30 ms por turno (as N melhores leituras do
        reconhecimento) e, nas falas com duas leituras, uma decisão a mais em paralelo (às vezes ~0,2 s de espera);
        e **perguntas a mais** (8% das falas num teste offline; 2% dos turnos numa rodada de ligações de teste). ``None``: o padrão da versão do motor
        (ligado no 0.4.9 e no 0.5.0). Desligada, a marca ``uncertain`` não tem os motivos ``stt_rival`` e
        ``stt_ambiguous``.
        **Recomendado desligar para público idoso ou que hesita muito**: na validação do 0.5.0, sem ela o
        objetivo cumprido subiu 10 pontos e o fim certo 18 nesse público (repetir a pergunta atrapalha quem já
        fala devagar); nesse caso use também ``end_of_turn="patient"``.

        ``dtmf`` (motor 0.5.1): as teclas do cliente chegam à Ermis. No Twilio, sempre (padrão); no ``websocket`` e
        no navegador, diga ``True`` quando a sua telefonia manda as teclas (``call.dtmf()``), ou elas valem a partir
        da primeira tecla. Um ``expect_slot`` com ``dtmf=True`` numa sessão sem teclado falha na hora
        (``SlotResult.reason == "dtmf_unavailable"``).

        ``echo`` (motor 0.5.2, ligado por padrão nele): a voz do próprio agente voltando pela linha (navegador sem
        cancelamento de eco, viva-voz) não interrompe o agente; o cliente falando por cima continua interrompendo.
        ``{"enabled": False}`` desliga. Sem custo de latência.

        ``monitoring`` (todas as versões, padrão ``True``): quando a ligação termina, a Ermis guarda o áudio em dois
        canais (cliente e agente), a conversa, os eventos e as métricas (latência de cada etapa, entendimento, dados
        ditados, interrupções, qualidade da linha). Leia com :meth:`monitoring`, :meth:`monitoring_audio` e
        :meth:`monitoring_transcript`, ou na página Ligações da plataforma. ``False``: nada desta ligação fica
        guardado (use nas ligações que não podem ser gravadas). Sem custo de latência.

        ``profile`` (motor 0.5.3; ``"latency"``, ``"balanced"`` ou ``"accuracy"``; ver :data:`ermis.options.Profile`):
        escolhe de uma vez ``end_of_turn``, ``transcription_priority``, ``precise_wait_ms`` e ``early_turn``. Os
        campos que você mandar ganham dele.

        ``early_turn``: no motor 0.5.3 o padrão é ``{"speculate": True}``: a transcrição e a decisão começam na pausa
        do cliente e são descartadas se ele voltar a falar. **Sem custo de latência** (ela cai: −0,26 s por turno na
        bateria, −0,37 a −0,42 s na CPU da produção) **nem de acurácia** (a fala que continua nunca usa esse trabalho,
        e o turno espera quando o texto da pausa termina aberto); o custo é processamento (as transcrições e decisões
        das pausas em que o cliente continua: ~2 transcrições e ~1 decisão por minuto de ligação).
        ``{"speculate": False}`` desliga. ``close_on_complete_text`` continua desligado por padrão (nenhum ganho de
        latência medido sobre a especulação, e mais cortes em fala humana).

        ``hotwords_in_stt`` (motor 0.5.3; padrão desligado): o ``vocabulary`` também orienta o reconhecimento
        rápido, que prefere a leitura com o termo quando o áudio a sustenta (nunca escreve um termo que o áudio não
        sustenta). Num teste offline, o termo certo subiu 8 a 13 pontos sobre a correção do vocabulário sozinha; na
        CPU da produção, WER 9,2% → 6,5%. **Adiciona ~0,29 s por turno** na CPU da produção (o reconhecimento lê o
        arquivo da fala com um beam) e ainda não vale nos caminhos em streaming. Vale sobretudo com
        ``transcription_priority="latency"``, em que o texto do turno é o do reconhecimento rápido.

        ``guardrails`` (motor 0.5.3; desligado por padrão): checagens da fala do cliente e das falas do agente. Ex.:
        ``{"business": "Pizzaria", "caller": {"checks": ["injection", "abuse"]}, "agent": {"mode": "block",
        "rules": ["Nunca prometa desconto"]}, "fallback": "Nisso não consigo ajudar."}``. As do cliente vão na mesma
        avaliação da decisão (**sem latência a mais**) e chegam em ``Decision.guardrails``; as do agente, em
        ``"audit"``, só avisam (evento :class:`ermis.Guardrail`), e em ``"block"`` checam antes de tocar (**~0,2 s a
        mais por fala checada**) e trocam a fala reprovada pelo ``fallback``. ``speak(check=False)`` pula uma fala.

        ``sentiment`` (desligado por padrão; ver :class:`ermis.SentimentOptions`): o sentimento do cliente em cada
        fala (``negative``, ``neutral`` ou ``positive``). Ex.: ``SentimentOptions(enabled=True,
        sensitivity="conservative")`` ou ``{"enabled": True}``. Cada ``Decision`` traz ``sentiment`` e logo depois
        chega o evento :class:`ermis.CustomerSentiment`, com ``negative_streak``. **Sem latência perceptível** (vai
        na mesma avaliação da decisão). ``sensitivity`` (Ermis Voice API 0.5.4): ``"conservative"``, ``"balanced"``
        (padrão) ou ``"sensitive"``; ``min_probability`` ganha dele. A Ermis só observa: o que fazer com o
        sentimento (passar para um humano, medir a satisfação) é decisão sua.

        ``emotion`` (Ermis Voice API 0.6.0, desligado por padrão; ver :class:`ermis.EmotionOptions`): a emoção do
        cliente em cada fala, no evento :class:`ermis.CustomerEmotion`. Roda em paralelo e nunca segura a resposta.
        ``speaking_style`` (ver :class:`ermis.SpeakingStyleOptions`): com ``mode="auto"``, as próximas respostas saem
        no tom adequado (raiva -> calmo). O tom precisa de uma voz que aceite: hoje, a do seu próprio ``tts``; nas
        demais a fala sai normal e chega uma vez o aviso ``style_unsupported``.

        ``ask_again_on_ambiguous_stt``, na CPU da produção: as N leituras custam ~0,2 s por turno quando o
        reconhecimento rápido lê o arquivo da fala (+26 ms em streaming).
        """
        body = session_body(
            transport=transport,
            audio_format=audio_format,
            language=language,
            voice=voice,
            auto_decide=auto_decide,
            partial_transcripts=partial_transcripts,
            transcription_priority=transcription_priority,
            precise_wait_ms=precise_wait_ms,
            turn_detection=turn_detection,
            end_of_turn=end_of_turn,
            ask_again_on_ambiguous_stt=ask_again_on_ambiguous_stt,
            early_turn=early_turn,
            custom_intents=custom_intents,
            vocabulary=vocabulary,
            guard=guard,
            vad=vad,
            barge_in=barge_in,
            waiting=waiting,
            max_duration_s=max_duration_s,
            metadata=metadata,
            dtmf=dtmf,
            echo=echo,
            monitoring=monitoring,
            profile=profile,
            hotwords_in_stt=hotwords_in_stt,
            guardrails=guardrails,
            sentiment=sentiment,
            emotion=emotion,
            speaking_style=speaking_style,
            tts=tts,
        )
        data = await self._client._request("POST", f"{VOICE_PATH}/sessions", json=body)
        return Session(
            session_id=data["session_id"],
            audio_url=data["audio_url"],
            control_url=data["control_url"],
            session_token=data["session_token"],
            raw=data,
        )

    async def get(self, session_id: str) -> dict[str, Any]:
        """Estado da sessão e segundos cobrados até agora."""
        return await self._client._request("GET", f"{VOICE_PATH}/sessions/{session_id}")

    async def end(self, session_id: str) -> None:
        """Encerra a sessão pelo REST (o mesmo que ``call.end()`` no canal de controle)."""
        await self._client._request("DELETE", f"{VOICE_PATH}/sessions/{session_id}")

    async def monitoring(self, session_id: str) -> dict[str, Any]:
        """O que a ligação guardou (``monitoring``), depois que ela terminou: ``metrics`` e ``conversation``.

        ``metrics``: ``call`` (duração, créditos, motivo do fim), ``talk`` (fala de cada lado, silêncio), ``turns``,
        ``latency_ms`` (cada etapa: ``count``, ``mean``, ``p50``, ``p90``, ``max``), ``understanding``, ``slots``,
        ``interruptions``, ``waiting``, ``line``, ``dtmf``, ``errors``. ``conversation``: as falas, com ``t`` (segundos
        desde o início do áudio), ``speaker`` (``"caller"`` ou ``"agent"``) e ``text``. Sessão ainda em andamento:
        ``APIError`` com ``status`` 409; sem monitoramento, ou de outra chave: ``status`` 404.
        """
        return await self._client._request("GET", f"{VOICE_PATH}/sessions/{session_id}/monitoring")

    async def monitoring_audio(self, session_id: str) -> bytes:
        """O áudio da ligação: WAV, 8 kHz, dois canais (esquerda: o cliente; direita: o agente)."""
        return await self._client._request("GET", f"{VOICE_PATH}/sessions/{session_id}/monitoring/audio.wav", raw=True)

    async def monitoring_transcript(self, session_id: str) -> str:
        """A conversa em texto, uma linha por fala, com o tempo (``[00:03.90] Cliente: ...``)."""
        data = await self._client._request(
            "GET", f"{VOICE_PATH}/sessions/{session_id}/monitoring/conversation.txt", raw=True
        )
        return data.decode("utf-8")


class Ermis:
    """Cliente assíncrono da Ermis Voice API.

    Use só no seu servidor: ele carrega a sua chave de API.

    ::

        ermis = Ermis()  # lê ERMIS_API_KEY
        voices = await ermis.voices.list()
        session = await ermis.sessions.create(transport="twilio", voice=voices[0].id)
        async with ermis.connect(session) as call:
            async for event in call:
                ...
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_key = api_key or os.environ.get("ERMIS_API_KEY", "")
        if not self.api_key:
            raise AuthenticationError("informe api_key ou defina ERMIS_API_KEY")
        self.base_url = (base_url or os.environ.get("ERMIS_API_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._http = http_client or httpx.AsyncClient(base_url=self.base_url, timeout=timeout)
        self.sessions = _Sessions(self)
        self.voices = _Voices(self)

    @property
    def sandbox(self) -> bool:
        """``True`` com chaves ``ek_test_…``."""
        return self.api_key.startswith("ek_test_")

    def _auth(self) -> dict[str, str]:
        # O User-Agent diz a versão do SDK: numa rota de outra versão, a API responde qual instalar
        return {"Authorization": f"Bearer {self.api_key}", "User-Agent": USER_AGENT}

    async def _request(self, method: str, path: str, *, raw: bool = False, **kwargs: Any) -> Any:
        try:
            resp = await self._http.request(method, path, headers=self._auth(), **kwargs)
        except httpx.TransportError as exc:  # endereço errado, sem rede, DNS: diz onde tentou e o que conferir
            raise APIError(
                f"não foi possível conectar à Voice API em {self.base_url} ({exc.__class__.__name__}: {exc}); "
                "confira ERMIS_API_URL e a sua conexão"
            ) from exc
        if resp.is_error:
            code = None
            try:
                error = resp.json()
                message = error.get("message", "") if isinstance(error, dict) else ""
                code = error.get("error") if isinstance(error, dict) else None
            except ValueError:
                message = resp.text
            raise from_http(resp.status_code, message, code=code, request_id=resp.headers.get("x-request-id"))
        if raw:
            return resp.content
        return resp.json() if resp.content else None

    async def usage(self, *, limit: int = 50, before: int | None = None) -> dict[str, Any]:
        """Lançamentos financeiros: ``entries`` e ``next_cursor`` para a próxima página."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise InvalidRequestError("limit deve ser um inteiro entre 1 e 100")
        if before is not None and (type(before) is not int or before < 1):
            raise InvalidRequestError("before deve ser um cursor inteiro positivo")
        params = {"limit": str(limit)}
        if before is not None:
            params["before"] = str(before)
        return await self._request("GET", "/v1/usage", params=params)

    async def balance(self) -> dict[str, Any]:
        """Carteira oficial: balance, reserved_credits e available_credits."""
        return await self._request("GET", "/v1/account/balance")

    def connect(self, session: Session | str, *, normalize_text: bool = True) -> _CallConnector:
        """Abre o canal de controle de ``session`` (ou de uma ``control_url``). Use com ``async with``.

        ``normalize_text`` (padrão ``True``): cada fala passa por :func:`ermis.normalize_for_speech` antes de
        ir para a voz (números por extenso, valores, datas, e-mails, sem markdown nem emojis).
        """
        url = session.control_url if isinstance(session, Session) else session
        return _CallConnector(url, self._auth(), normalize_text)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> Ermis:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


class _CallConnector:
    def __init__(self, url: str, headers: dict[str, str], normalize_text: bool) -> None:
        self._url = url
        self._headers = headers
        self._normalize_text = normalize_text
        self._call: Call | None = None

    async def __aenter__(self) -> Call:
        try:
            ws = await ws_connect(self._url, additional_headers=self._headers, max_size=2**22)
        except InvalidStatus as exc:
            raise from_http(exc.response.status_code, "não foi possível abrir o canal de controle") from exc
        self._call = Call(ws, normalize_text=self._normalize_text)
        self._call._start()
        return self._call

    async def __aexit__(self, *exc: object) -> None:
        if self._call:
            await self._call.close()
