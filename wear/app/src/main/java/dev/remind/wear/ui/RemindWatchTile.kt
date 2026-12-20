package dev.remind.wear.ui

import android.content.Context
import androidx.wear.protolayout.ActionBuilders
import androidx.wear.protolayout.ColorBuilders.argb
import androidx.wear.protolayout.DimensionBuilders.dp
import androidx.wear.protolayout.LayoutElementBuilders
import androidx.wear.protolayout.ModifiersBuilders
import androidx.wear.protolayout.ResourceBuilders
import androidx.wear.protolayout.TimelineBuilders
import androidx.wear.tiles.RequestBuilders
import androidx.wear.tiles.TileBuilders
import androidx.wear.tiles.TileService
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import dev.remind.wear.WearStore

class RemindWatchTile : TileService() {
    override fun onTileRequest(requestParams: RequestBuilders.TileRequest): ListenableFuture<TileBuilders.Tile> {
        val state = WearStore.state.value
        val openAction = ActionBuilders.LaunchAction.Builder()
            .setAndroidActivity(
                ActionBuilders.AndroidActivity.Builder()
                    .setPackageName(packageName)
                    .setClassName(MainActivity::class.java.name)
                    .addKeyToExtraMapping(
                        MainActivity.EXTRA_AUTO_START,
                        ActionBuilders.booleanExtra(!state.isRecording),
                    )
                    .build(),
            )
            .build()

        val label = if (state.isRecording) "Recording · Tap to open" else "Tap to record"
        val accent = if (state.isRecording) 0xFF38E8FF.toInt() else 0xFFEA6A2A.toInt()

        val layout = LayoutElementBuilders.Box.Builder()
            .setModifiers(
                ModifiersBuilders.Modifiers.Builder()
                    .setBackground(
                        ModifiersBuilders.Background.Builder()
                            .setColor(argb(0xFF0A071D.toInt()))
                            .build(),
                    )
                    .setClickable(
                        ModifiersBuilders.Clickable.Builder()
                            .setId("toggle_record")
                            .setOnClick(openAction)
                            .build(),
                    )
                    .build(),
            )
            .addContent(
                LayoutElementBuilders.Column.Builder()
                    .addContent(
                        LayoutElementBuilders.Text.Builder()
                            .setText("reMIND")
                            .setFontStyle(
                                LayoutElementBuilders.FontStyle.Builder()
                                    .setColor(argb(0xFFF5F1EC.toInt()))
                                    .setSize(androidx.wear.protolayout.DimensionBuilders.sp(18f))
                                    .build(),
                            )
                            .build(),
                    )
                    .addContent(
                        LayoutElementBuilders.Spacer.Builder().setHeight(dp(8f)).build(),
                    )
                    .addContent(
                        LayoutElementBuilders.Text.Builder()
                            .setText(label)
                            .setFontStyle(
                                LayoutElementBuilders.FontStyle.Builder()
                                    .setColor(argb(accent))
                                    .setSize(androidx.wear.protolayout.DimensionBuilders.sp(13f))
                                    .build(),
                            )
                            .build(),
                    )
                    .build(),
            )
            .build()

        val timeline = TimelineBuilders.Timeline.Builder()
            .addTimelineEntry(
                TimelineBuilders.TimelineEntry.Builder()
                    .setLayout(LayoutElementBuilders.Layout.Builder().setRoot(layout).build())
                    .build(),
            )
            .build()

        val tile = TileBuilders.Tile.Builder()
            .setResourcesVersion(RESOURCES_VERSION)
            .setTileTimeline(timeline)
            .build()
        return Futures.immediateFuture(tile)
    }

    override fun onTileResourcesRequest(
        requestParams: RequestBuilders.ResourcesRequest,
    ): ListenableFuture<ResourceBuilders.Resources> {
        return Futures.immediateFuture(
            ResourceBuilders.Resources.Builder().setVersion(RESOURCES_VERSION).build(),
        )
    }

    companion object {
        private const val RESOURCES_VERSION = "1"

        fun requestUpdate(context: Context) {
            try {
                getUpdater(context).requestUpdate(RemindWatchTile::class.java)
            } catch (_: Throwable) {
            }
        }
    }
}
