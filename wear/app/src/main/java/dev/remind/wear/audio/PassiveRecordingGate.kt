package dev.remind.wear.audio

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

/**
 * Coordinates temporary suspension of passive all-day ambient recording while an active
 * Codec voice turn owns the watch microphone or speaker, keeping the foreground service
 * alive so Android 14-16 microphone FGS privileges are retained when resuming.
 */
class PassiveRecordingGate {
    private val lock = Object()
    private val holdCount = AtomicInteger(0)
    private val recorderHoldingMic = AtomicBoolean(false)
    @Volatile
    private var micReleasedLatch: CountDownLatch? = null

    val isGated: Boolean
        get() = holdCount.get() > 0

    val isMicHeldByPassive: Boolean
        get() = recorderHoldingMic.get()

    fun markPassiveMicAcquired() {
        synchronized(lock) {
            recorderHoldingMic.set(true)
        }
    }

    fun markPassiveMicReleased() {
        synchronized(lock) {
            recorderHoldingMic.set(false)
            micReleasedLatch?.countDown()
            micReleasedLatch = null
        }
    }

    /**
     * Acquires a Codec hold on the gate. Invokes [interruptPassiveMic] if passive capture
     * currently holds the microphone, then waits up to [timeoutMs] for passive capture to
     * release it cleanly. Returns true if passive capture was active and is now paused.
     */
    fun acquire(
        timeoutMs: Long = 1_500L,
        interruptPassiveMic: () -> Unit = {},
    ): Boolean {
        val latch: CountDownLatch?
        val wasHoldingMic: Boolean
        synchronized(lock) {
            holdCount.incrementAndGet()
            wasHoldingMic = recorderHoldingMic.get()
            latch = if (wasHoldingMic) {
                CountDownLatch(1).also { micReleasedLatch = it }
            } else {
                null
            }
        }
        if (wasHoldingMic) {
            interruptPassiveMic()
            if (latch != null) {
                try {
                    latch.await(timeoutMs, TimeUnit.MILLISECONDS)
                } catch (_: InterruptedException) {
                    Thread.currentThread().interrupt()
                }
            }
        }
        return wasHoldingMic
    }

    fun release() {
        synchronized(lock) {
            val next = (holdCount.get() - 1).coerceAtLeast(0)
            holdCount.set(next)
            if (next == 0) {
                lock.notifyAll()
            }
        }
    }

    fun releaseAll() {
        synchronized(lock) {
            holdCount.set(0)
            lock.notifyAll()
        }
    }

    fun awaitWhileGated(isStillRunning: () -> Boolean) {
        synchronized(lock) {
            while (holdCount.get() > 0 && isStillRunning()) {
                try {
                    lock.wait(250L)
                } catch (_: InterruptedException) {
                    Thread.currentThread().interrupt()
                    return
                }
            }
        }
    }

    fun wakeWaiters() {
        synchronized(lock) {
            lock.notifyAll()
        }
    }
}
