import type {
  HostToWebviewMessage,
  RpcMethod,
  RpcMethodMap,
  WebviewToHostMessage,
} from "../src/protocol";

export interface VsCodeApiLike {
  postMessage(message: unknown): void;
  getState<T = unknown>(): T | undefined;
  setState<T = unknown>(state: T): void;
}

declare function acquireVsCodeApi(): VsCodeApiLike;

let cachedApi: VsCodeApiLike | null = null;

function getVsCodeApi(): VsCodeApiLike {
  if (cachedApi) {
    return cachedApi;
  }
  if (typeof acquireVsCodeApi === "function") {
    cachedApi = acquireVsCodeApi();
    return cachedApi;
  }
  // Safe fallback for unit tests / standalone dev previews.
  let memoryState: unknown = undefined;
  cachedApi = {
    postMessage: (msg) => {
      window.postMessage(msg, "*");
    },
    getState: <T = unknown>() => memoryState as T | undefined,
    setState: <T = unknown>(state: T) => {
      memoryState = state;
    },
  };
  return cachedApi;
}

export interface RpcClientError extends Error {
  status?: number;
  code?: string | null;
  active_session_id?: string | null;
  active_session_title?: string | null;
  active_run_id?: string | null;
  resource_pool?: string | null;
  drifted_files?: string[];
}

export interface AgentHostBridge {
  rpc<M extends RpcMethod>(
    method: M,
    params: RpcMethodMap[M]["params"],
    timeoutMs?: number,
  ): Promise<RpcMethodMap[M]["result"]>;
  notifyReady(): void;
  onHostMessage(listener: (message: HostToWebviewMessage) => void): () => void;
}

let seq = 0;

const RPC_DEFAULT_TIMEOUT_MS = 30_000;
const RPC_METHOD_TIMEOUTS_MS: Partial<Record<RpcMethod, number>> = {
  compactSession: 120_000,
  generateCommitMessage: 120_000,
  sendMessage: 30_000,
  resolveApproval: 30_000,
};

export function createVsCodeHostBridge(customApi?: VsCodeApiLike): AgentHostBridge {
  const api = customApi ?? getVsCodeApi();
  const pending = new Map<
    string,
    {
      resolve: (val: unknown) => void;
      reject: (err: RpcClientError) => void;
      timer: ReturnType<typeof setTimeout> | null;
    }
  >();
  const listeners = new Set<(message: HostToWebviewMessage) => void>();

  const handleWindowMessage = (event: MessageEvent) => {
    const data = event.data as HostToWebviewMessage | undefined;
    if (!data || typeof data !== "object" || typeof data.type !== "string") {
      return;
    }
    if (data.type === "rpc_response") {
      const entry = pending.get(data.id);
      if (!entry) {
        return;
      }
      pending.delete(data.id);
      if (entry.timer !== null) {
        clearTimeout(entry.timer);
      }
      if (data.ok) {
        entry.resolve(data.result);
      } else {
        const err = new Error(data.error.message) as RpcClientError;
        err.status = data.error.status;
        err.code = data.error.code;
        err.active_session_id = data.error.active_session_id;
        err.active_session_title = data.error.active_session_title;
        err.active_run_id = data.error.active_run_id;
        err.resource_pool = data.error.resource_pool;
        err.drifted_files = data.error.drifted_files;
        entry.reject(err);
      }
      return;
    }
    for (const listener of listeners) {
      listener(data);
    }
  };

  window.addEventListener("message", handleWindowMessage);

  return {
    rpc<M extends RpcMethod>(
      method: M,
      params: RpcMethodMap[M]["params"],
      timeoutMs?: number,
    ): Promise<RpcMethodMap[M]["result"]> {
      const effectiveTimeoutMs =
        timeoutMs !== undefined
          ? timeoutMs
          : (RPC_METHOD_TIMEOUTS_MS[method] ?? RPC_DEFAULT_TIMEOUT_MS);
      seq += 1;
      const id = `rpc_${Date.now()}_${seq}`;
      const message: WebviewToHostMessage = {
        type: "rpc_request",
        id,
        method,
        params: params as Record<string, unknown>,
      };
      return new Promise<RpcMethodMap[M]["result"]>((resolve, reject) => {
        const timer =
          effectiveTimeoutMs > 0
            ? setTimeout(() => {
              pending.delete(id);
              reject(new Error(`RPC timeout (${method}) after ${effectiveTimeoutMs}ms`));
            }, effectiveTimeoutMs)
            : null;
        pending.set(id, {
          resolve: resolve as (val: unknown) => void,
          reject,
          timer,
        });
        api.postMessage(message);
      });
    },
    notifyReady() {
      const msg: WebviewToHostMessage = { type: "webview_ready" };
      api.postMessage(msg);
    },
    onHostMessage(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
