import { useCallback, useEffect, useRef, useState } from "react";

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  isFinal: boolean;
  length: number;
  [index: number]: SpeechRecognitionAlternativeLike;
}

interface SpeechRecognitionResultEventLike {
  results: {
    length: number;
    [index: number]: SpeechRecognitionResultLike;
  };
}

interface SpeechRecognitionErrorEventLike {
  error: string;
  message?: string;
}

export interface BrowserSpeechRecognitionInstance {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  processLocally?: boolean;
  onresult: ((event: SpeechRecognitionResultEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort?: () => void;
}

export interface BrowserSpeechRecognitionConstructor {
  new (): BrowserSpeechRecognitionInstance;
  available?: (options?: { langs?: string[]; processLocally?: boolean }) => Promise<string>;
  install?: (options?: { langs?: string[]; processLocally?: boolean }) => Promise<boolean>;
}

function getSpeechRecognitionCtor(): BrowserSpeechRecognitionConstructor | null {
  if (typeof window === "undefined") {
    return null;
  }
  const win = window as unknown as {
    SpeechRecognition?: BrowserSpeechRecognitionConstructor;
    webkitSpeechRecognition?: BrowserSpeechRecognitionConstructor;
  };
  return win.SpeechRecognition ?? win.webkitSpeechRecognition ?? null;
}

export interface UseSpeechRecognitionOptions {
  lang?: string;
  onTranscript?: (transcript: {
    finalText: string;
    interimText: string;
    combinedText: string;
  }) => void;
}

export interface UseSpeechRecognitionResult {
  supported: boolean;
  isListening: boolean;
  packInstallNeeded: boolean;
  installingPack: boolean;
  error: string | null;
  start: () => Promise<void>;
  stop: () => void;
  installVoicePack: () => Promise<void>;
  clearError: () => void;
}

export function useSpeechRecognition(
  options: UseSpeechRecognitionOptions = {},
): UseSpeechRecognitionResult {
  const { lang = "en-US", onTranscript } = options;

  const [supported, setSupported] = useState<boolean>(() => Boolean(getSpeechRecognitionCtor()));
  const [isListening, setIsListening] = useState(false);
  const [packInstallNeeded, setPackInstallNeeded] = useState(false);
  const [installingPack, setInstallingPack] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const recognitionRef = useRef<BrowserSpeechRecognitionInstance | null>(null);
  const onTranscriptRef = useRef(onTranscript);
  onTranscriptRef.current = onTranscript;
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    setSupported(Boolean(getSpeechRecognitionCtor()));
    return () => {
      mountedRef.current = false;
      if (recognitionRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          /* ignore cleanup stop errors */
        }
        recognitionRef.current = null;
      }
    };
  }, []);

  const stop = useCallback(() => {
    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        /* ignore */
      }
      recognitionRef.current = null;
    }
    if (mountedRef.current) {
      setIsListening(false);
    }
  }, []);

  const start = useCallback(async () => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      if (mountedRef.current) {
        setSupported(false);
        setError("Live dictation is not supported in this browser.");
      }
      return;
    }

    if (recognitionRef.current) {
      try {
        recognitionRef.current.stop();
      } catch {
        /* ignore */
      }
      recognitionRef.current = null;
    }

    setError(null);
    setPackInstallNeeded(false);

    const recognition = new Ctor();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = lang;

    // Prefer on-device speech recognition when supported; fall back cleanly otherwise
    if (typeof Ctor.available === "function") {
      try {
        const availability = await Ctor.available({
          langs: [lang],
          processLocally: true,
        });
        if (availability !== "unavailable") {
          recognition.processLocally = true;
        }
      } catch {
        // Fallback cleanly to standard browser speech recognition
      }
    } else if ("processLocally" in recognition) {
      recognition.processLocally = true;
    }

    recognition.onresult = (event) => {
      const finals: string[] = [];
      const interims: string[] = [];
      for (let i = 0; i < event.results.length; i += 1) {
        const result = event.results[i];
        const piece = result?.[0]?.transcript?.trim() ?? "";
        if (!piece) {
          continue;
        }
        if (result.isFinal) {
          finals.push(piece);
        } else {
          interims.push(piece);
        }
      }
      const finalText = finals.join(" ").trim();
      const interimText = interims.join(" ").trim();
      const combinedText = [finalText, interimText].filter(Boolean).join(" ").trim();
      onTranscriptRef.current?.({ finalText, interimText, combinedText });
    };

    recognition.onerror = (event) => {
      if (!mountedRef.current) {
        return;
      }
      if (event.error === "service-not-allowed") {
        recognitionRef.current = null;
        setIsListening(false);
        setPackInstallNeeded(true);
        setError(null);
        return;
      }
      if (event.error === "not-allowed" || event.error === "audio-capture") {
        recognitionRef.current = null;
        setIsListening(false);
        setError("Microphone permission denied or microphone unavailable.");
        return;
      }
      if (event.error !== "aborted" && event.error !== "no-speech") {
        recognitionRef.current = null;
        setIsListening(false);
        setError(`Dictation error: ${event.error}`);
      }
    };

    recognition.onend = () => {
      if (recognitionRef.current === recognition) {
        recognitionRef.current = null;
      }
      if (mountedRef.current) {
        setIsListening(false);
      }
    };

    recognitionRef.current = recognition;
    try {
      recognition.start();
      if (mountedRef.current) {
        setIsListening(true);
      }
    } catch (err) {
      recognitionRef.current = null;
      if (mountedRef.current) {
        setIsListening(false);
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  }, [lang]);

  const installVoicePack = useCallback(async () => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor || typeof Ctor.install !== "function") {
      setError("On-device voice pack installation is unavailable in this browser.");
      return;
    }
    setInstallingPack(true);
    setError(null);
    try {
      const installed = await Ctor.install({ langs: [lang], processLocally: true });
      if (!mountedRef.current) {
        return;
      }
      if (installed) {
        setPackInstallNeeded(false);
        await start();
      } else {
        setError("Could not install the on-device voice pack.");
      }
    } catch (err) {
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (mountedRef.current) {
        setInstallingPack(false);
      }
    }
  }, [lang, start]);

  const clearError = useCallback(() => {
    setError(null);
    setPackInstallNeeded(false);
  }, []);

  return {
    supported,
    isListening,
    packInstallNeeded,
    installingPack,
    error,
    start,
    stop,
    installVoicePack,
    clearError,
  };
}
