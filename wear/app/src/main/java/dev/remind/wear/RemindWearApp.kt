package dev.remind.wear

import android.app.Application
import dev.remind.wear.sync.WearChunkQueue

class RemindWearApp : Application() {
    override fun onCreate() {
        super.onCreate()
        WearStore.init(this)
        WearChunkQueue.refreshState(this)
    }
}
