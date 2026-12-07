import { BaseApp } from '@zeppos/zml/base-app'

const SHAKE_TIMEOUT_MS = 15000

App(
  BaseApp({
    globalData: {},
    onCreate() {
      if (this.messaging) {
        this.messaging.shakeTimeout = SHAKE_TIMEOUT_MS
        const transport = this.messaging.transport
        if (transport && typeof transport.fork === 'function') {
          const origFork = transport.fork.bind(transport)
          transport.fork = (ms) => {
            // Evita re-enviar el saludo BLE cuando ya se completo (bug en zml 0.0.43).
            if (transport.shakeStatus === 3 && transport.waitingShakePromise) {
              return transport.waitingShakePromise
            }
            return origFork(ms)
          }
        }
      }
    },
    onDestroy() {
      const transport = this.messaging && this.messaging.transport
      if (transport && typeof transport.clearShakeTimer === 'function') {
        transport.clearShakeTimer()
      }
    },
  }),
)
