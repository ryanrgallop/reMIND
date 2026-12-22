package dev.remind.wear.sync

import android.content.Context
import android.util.Log
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import dev.remind.wear.WearStore

/**
 * OS-scheduled background uploader armed via WorkManager whenever chunks are queued.
 * Required on Android 8+ / Wear OS 3-6 because static ACTION_POWER_CONNECTED manifest
 * receivers are blocked by background execution limits.
 */
class WearChargerSyncWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        Log.i(TAG, "WearChargerSyncWorker started (attempt=$runAttemptCount)")
        WearSyncManager.drainIfAllowed(applicationContext, force = false)

        val remaining = WearChunkQueue.waiting(WearChunkQueue.pendingDir(applicationContext))
        if (remaining.isEmpty()) {
            return Result.success()
        }

        val (_, charging) = WearStore.refreshBattery(applicationContext)
        val chargerOnly = WearStore.state.value.uploadOnlyOnCharger
        if (chargerOnly && !charging) {
            WearSyncManager.scheduleChargerDrain(applicationContext)
            return Result.success()
        }

        return if (runAttemptCount < MAX_RETRIES) {
            Result.retry()
        } else {
            if (chargerOnly) {
                WearSyncManager.scheduleChargerDrain(applicationContext)
            }
            Result.failure()
        }
    }

    companion object {
        private const val TAG = "RemindWearWorker"
        private const val MAX_RETRIES = 6
    }
}
