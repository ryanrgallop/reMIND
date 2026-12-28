package dev.remind.wear

import android.app.Application
import dev.remind.wear.sync.WearChunkQueue
import dev.remind.wear.sync.WearCodecStore
import dev.remind.wear.sync.WearSyncManager

class RemindWearApp : Application() {
    override fun onCreate() {
        super.onCreate()
        WearStore.init(this)
        WearCodecStore.init(this)
        WearChunkQueue.recoverOrphanedParts(this)
        WearChunkQueue.refreshState(this)
        WearSyncManager.schedulePendingDrainWork(this)
    }
}
