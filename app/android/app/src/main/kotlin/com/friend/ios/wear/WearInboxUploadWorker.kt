package com.friend.ios.wear

import android.content.Context
import android.util.Log
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

/**
 * Decoupled background uploader that drains chunks already durably stored in `wear_inbox`
 * to `/v2/sync-local-files`. Completely isolated from Wear OS Bluetooth channel I/O.
 */
class WearInboxUploadWorker(
    appContext: Context,
    params: WorkerParameters,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val pendingBefore = WearBridgeStore.pendingInboxFiles(applicationContext).size
        if (pendingBefore == 0) {
            return@withContext Result.success()
        }
        Log.i(TAG, "WearInboxUploadWorker starting (pending=$pendingBefore attempt=$runAttemptCount)")
        val uploaded = WearBridgeStore.drainInbox(applicationContext)
        val remaining = WearBridgeStore.pendingInboxFiles(applicationContext).size
        Log.i(TAG, "WearInboxUploadWorker finished (uploaded=$uploaded remaining=$remaining)")
        if (remaining == 0) {
            Result.success()
        } else {
            Result.retry()
        }
    }

    companion object {
        private const val TAG = "RemindWearInboxWorker"
        private const val WORK_NAME = "remind_wear_inbox_upload"

        private fun buildRequest() = OneTimeWorkRequestBuilder<WearInboxUploadWorker>()
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build(),
            )
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            .build()

        fun enqueueOnChunkReceived(context: Context) {
            WorkManager.getInstance(context.applicationContext)
                .enqueueUniqueWork(WORK_NAME, ExistingWorkPolicy.APPEND_OR_REPLACE, buildRequest())
        }

        fun enqueueImmediate(context: Context) {
            WorkManager.getInstance(context.applicationContext)
                .enqueueUniqueWork(WORK_NAME, ExistingWorkPolicy.REPLACE, buildRequest())
        }
    }
}
