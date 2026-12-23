"""Opções de criação de sessão (corpo de ``POST /v1/voice/sessions``).

Todos os campos são opcionais: o que ficar ``UNSET`` não é enviado e a Ermis
usa o padrão documentado.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal


class _Unset:
    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET: Any = _Unset()
"""Marca um campo não informado (diferente de ``None``, que desliga o recurso)."""


def _compact(obj: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in fields(obj):
        value = getattr(obj, f.name)
        if value is UNSET:
            continue
        out[f.name] = list(value) if isinstance(value, tuple) else value
    return out


@dataclass(frozen=True)
class WaitingOptions:
    """O que o cliente final ouve enquanto a sua IA prepara a resposta.

    A Ermis fala essas frases sozinha. ``None`` em ``filler_after_ms``,
    ``patience_after_ms`` ou ``timeout_ms`` desliga aquela etapa.
    """

    filler_after_ms: int | None = UNSET
    filler_messages: list[str] | tuple[str, ...] = UNSET
    filler_by_intent: dict[str, list[str]] = UNSET
    """Frases de espera por intenção (``complaint``, ``question_service``…); ``{}`` desliga."""
    gap_after_ms: int | None = UNSET
    """Silêncio entre a frase de espera e a sua resposta (padrão 600 ms); ``None`` desliga."""
    patience_after_ms: int | None = UNSET
    patience_every_ms: int = UNSET
    patience_messages: list[str] | tuple[str, ...] = UNSET
    timeout_ms: int | None = UNSET
    timeout_message: str = UNSET
    timeout_action: Literal["apologize", "end"] = UNSET

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


@dataclass(frozen=True)
class BargeInOptions:
    """Interrupção do agente pelo cliente final."""

    enabled: bool = UNSET
    min_speech_ms: int = UNSET

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


@dataclass(frozen=True)
class VadOptions:
    """Detecção de fim de fala."""

    min_silence_ms: int = UNSET

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


@dataclass(frozen=True)
class ElevenLabsTts:
    """A sua conta da ElevenLabs como TTS da chamada, no lugar do TTS da Ermis.

    A chave vai só na criação da sessão: a Ermis não a guarda nem a mostra (``GET`` da sessão traz só
    ``provider``, ``voice`` e ``model_id``). Latência e qualidade da voz passam a ser as do seu provedor.
    """

    api_key: str = field(repr=False)
    voice_id: str
    model_id: str = UNSET  # padrão: eleven_flash_v2_5 (a de menor latência)
    language_code: str = UNSET  # padrão: o idioma da sessão ("pt-BR" -> "pt")
    voice_settings: dict[str, Any] = UNSET  # stability, similarity_boost, style, speed...
    timeout_s: float = UNSET

    def to_dict(self) -> dict[str, Any]:
        return {"provider": "elevenlabs", **_compact(self)}


@dataclass(frozen=True)
class HttpTts:
    """O seu próprio serviço de TTS, pelo contrato HTTP da Ermis.

    A Ermis faz ``POST url`` com ``{"text", "voice", "language"}`` e os ``headers`` dados; a resposta (200) é um
    stream de PCM16 mono little-endian em ``sample_rate``. A URL precisa ser https e pública.
    """

    url: str
    headers: dict[str, str] = field(default=UNSET, repr=False)
    voice: str = UNSET
    sample_rate: int = UNSET  # 8000, 16000, 22050, 24000 (padrão), 44100 ou 48000
    timeout_s: float = UNSET

    def to_dict(self) -> dict[str, Any]:
        return {"provider": "http", **_compact(self)}


Transport = Literal["twilio", "browser", "websocket"]
AudioFormat = Literal["mulaw_8k", "pcm16_48k"]
EndOfTurn = Literal["fast", "balanced", "patient"]
"""Quanto a Ermis espera depois que o cliente para de falar, antes de responder (``end_of_turn``).

Troca latência por acurácia; medido em fala humana ao telefone (português, 8 kHz):

- ``"fast"``: 0,43 s em média até o fim do turno; 42% das pausas de quem ia continuar viram fim de turno.
- ``"balanced"`` (padrão no motor 0.5.0): **+0,16 s em todo turno** em relação ao ``"fast"`` (0,60 s); 23% das pausas.
- ``"patient"``: **+0,37 s em todo turno** (0,80 s); 9% das pausas.

Sem ``end_of_turn``, vale o padrão da versão do motor: ``"balanced"`` no 0.5.0, ``"fast"`` até o 0.4.9. Os campos
``vad`` e ``early_turn`` que você mandar ganham do perfil (não mande ``early_turn.close_on_complete_text`` se quiser
que o perfil decida).
"""

SentimentSensitivity = Literal["conservative", "balanced", "sensitive"]
"""O quanto a leitura do sentimento marca ``negative`` ou ``positive`` (``SentimentOptions.sensitivity``).

- ``"conservative"``: só casos claros. Quase não marca falas neutras, mas deixa passar os casos mais leves.
- ``"balanced"`` (padrão): o meio-termo.
- ``"sensitive"``: pega também os casos mais leves (reclamação contida, alívio discreto), ao custo de marcar mais
  falas neutras.
"""


@dataclass(frozen=True)
class SentimentOptions:
    """Sentimento do cliente em cada fala (``sessions.create(sentiment=...)``; desligado por padrão).

    Com ``enabled=True``, cada ``Decision`` traz ``sentiment`` e logo depois chega o evento
    :class:`ermis.CustomerSentiment`. Vale em todas as versões do motor; ``sensitivity`` a partir da Ermis Voice API
    0.5.4. Sem custo de latência perceptível (vai na mesma avaliação da decisão).
    """

    enabled: bool = UNSET
    sensitivity: SentimentSensitivity = UNSET
    """``"conservative"``, ``"balanced"`` (padrão) ou ``"sensitive"``; ver :data:`SentimentSensitivity`."""
    min_probability: float = UNSET
    """Avançado, de 0 a 1: o limiar exato de probabilidade para ``negative`` ou ``positive``; quando informado, vale
    no lugar de ``sensitivity`` (``conservative`` = 0,9, ``balanced`` = 0,7, ``sensitive`` = 0,3)."""

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


EmotionLabel = Literal["anger", "frustration", "sadness", "anxiety", "joy", "neutral"]
SpeakingStyle = Literal["neutral", "calm", "empathetic", "cheerful"]
"""O tom de uma fala do agente (``speak(style=...)``)."""


@dataclass(frozen=True)
class EmotionOptions:
    """Emoção do cliente em cada fala (``sessions.create(emotion=...)``; desligada por padrão).

    Com ``enabled=True``, o evento :class:`ermis.CustomerEmotion` chega quando a leitura fica pronta. Ela roda em
    paralelo ao turno: transcrição, decisão e resposta nunca esperam por ela.
    """

    enabled: bool = UNSET
    source: Literal["text", "audio", "both"] = UNSET
    """``"text"`` (as palavras; padrão, mais rápido), ``"audio"`` (a voz, mais lento) ou ``"both"`` (o texto na hora e,
    só se a voz mudar a leitura, um segundo evento da mesma fala com ``revised=True``)."""
    min_probability: float = UNSET
    """O limiar, de 0 a 1 (padrão: 0,7 no texto e 0,8 no áudio). Abaixo dele a fala vem ``neutral`` com
    ``confident=False``."""

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


@dataclass(frozen=True)
class SpeakingStyleOptions:
    """O que a emoção do cliente faz com o tom do agente (``sessions.create(speaking_style=...)``).

    Precisa de ``emotion`` ligado. O tom muda na hora e volta ao neutro depois de duas falas neutras seguidas; o
    ``style`` de um ``speak()`` seu sempre vence.
    """

    mode: Literal["off", "suggest", "auto"] = UNSET
    """``"off"`` (padrão), ``"suggest"`` (só informa ``suggested_style`` no evento) ou ``"auto"`` (as próximas
    respostas já saem no tom)."""
    map: dict[EmotionLabel, SpeakingStyle] = UNSET
    """Troca o tom de uma emoção. Padrão: ``anger`` e ``anxiety`` -> ``calm``, ``frustration`` e ``sadness`` ->
    ``empathetic``, ``joy`` -> ``cheerful``."""

    def to_dict(self) -> dict[str, Any]:
        return _compact(self)


Profile = Literal["latency", "balanced", "accuracy"]
"""Perfil da sessão (motor 0.5.3, ``profile``): uma combinação medida de ``end_of_turn``, ``transcription_priority``,
``precise_wait_ms`` e ``early_turn``, para escolher de uma vez o lado da troca entre latência e acurácia. Os campos
que você mandar ganham do perfil; o perfil ganha dos padrões do servidor. Sem perfil, cada campo tem o seu padrão.

- ``"latency"``: ``end_of_turn="fast"``, ``transcription_priority="latency"``, ``precise_wait_ms=500``,
  ``early_turn={"speculate": True, "close_on_complete_text": True}``. URA e respostas curtas numa linha boa: o turno
  fecha cedo e segue com o texto do reconhecimento rápido. −0,14 s por turno na bateria; 8 ligações por máquina na
  CPU da produção (6 nos outros). **Mais cortes** em quem pausa no meio da frase (42% das pausas em fala humana) e
  mais dado ditado errado com ruído (+11 pontos na bateria).
- ``"balanced"`` (o padrão do 0.5.3): ``end_of_turn="balanced"``, ``transcription_priority="balanced"``,
  ``early_turn={"speculate": True}``. As duas leituras do áudio em todo turno; o trabalho da pausa adiantado.
- ``"accuracy"``: ``end_of_turn="patient"``, ``transcription_priority="accuracy"``, ``early_turn={"speculate": True}``.
  Quem pausa e dita dados, linhas ruidosas, público idoso: a espera do fim de turno ~0,2 s maior (na bateria, +0,1 s
  por turno, não significativo), a conferência das falas duvidosas pela Camada 2; menos falas cortadas (11,5%
  contra 16,7%) e fim certo +18 pontos em quem dita dados.

Os números de latência e qualidade de cada perfil estão na documentação da API ("Latência × acurácia").
"""


def session_body(
    *,
    transport: Transport | Any = UNSET,
    audio_format: AudioFormat | Any = UNSET,
    language: str = UNSET,
    voice: str = UNSET,
    auto_decide: bool = UNSET,
    partial_transcripts: bool = UNSET,
    transcription_priority: Literal["balanced", "latency", "accuracy", "local_first", "local_only"] = UNSET,
    precise_wait_ms: int = UNSET,
    turn_detection: Literal["smart_turn", "silence"] = UNSET,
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
) -> dict[str, Any]:
    """Monta o corpo JSON de criação de sessão, sem os campos não informados.

    ``end_of_turn``: ver :data:`EndOfTurn` (**adiciona latência** fora de ``"fast"``: +0,16 s ou +0,37 s por turno;
    padrão ``"balanced"`` no motor 0.5.0).
    ``ask_again_on_ambiguous_stt``: ver ``Sessions.create`` (**adiciona latência**: +5 a +30 ms por turno, às vezes
    uma decisão a mais, ~0,2 s, e perguntas a mais).
    """
    raw = {
        "transport": transport,
        "audio_format": audio_format,
        "language": language,
        "voice": voice,
        "auto_decide": auto_decide,
        "partial_transcripts": partial_transcripts,
        "transcription_priority": transcription_priority,
        "precise_wait_ms": precise_wait_ms,
        "turn_detection": turn_detection,
        "end_of_turn": end_of_turn,
        "ask_again_on_ambiguous_stt": ask_again_on_ambiguous_stt,
        "early_turn": early_turn,
        "custom_intents": custom_intents
        if custom_intents is UNSET
        else [i if isinstance(i, dict) else asdict(i) for i in custom_intents],
        "vocabulary": vocabulary,
        "guard": guard,
        "vad": vad,
        "barge_in": barge_in,
        "waiting": waiting,
        "max_duration_s": max_duration_s,
        "metadata": metadata,
        "dtmf": dtmf,
        "echo": echo,
        "monitoring": monitoring,
        "profile": profile,
        "hotwords_in_stt": hotwords_in_stt,
        "guardrails": guardrails,
        "sentiment": sentiment,
        "emotion": emotion,
        "speaking_style": speaking_style,
        "tts": tts,
    }
    body: dict[str, Any] = {}
    for key, value in raw.items():
        if value is UNSET:
            continue
        body[key] = value.to_dict() if hasattr(value, "to_dict") else value
    return body
