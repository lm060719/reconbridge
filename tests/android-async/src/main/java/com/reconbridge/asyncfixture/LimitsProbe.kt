package com.reconbridge.asyncfixture

import android.app.Activity
import android.app.Instrumentation
import android.os.Bundle
import android.os.SystemClock
import com.reconbridge.tracer.AsyncTaskLinks
import org.json.JSONObject
import java.lang.ref.ReferenceQueue
import java.lang.ref.WeakReference

class LimitsProbe : Instrumentation() {
    override fun onCreate(arguments: Bundle?) { super.onCreate(arguments); start() }
    override fun onStart() {
        val output = Bundle()
        try {
            output.putString("limits", measure().toString())
            finish(Activity.RESULT_OK, output)
        } catch (e: Exception) {
            output.putString("error", e.toString())
            finish(Activity.RESULT_CANCELED, output)
        }
    }

    private fun heapBytes(): Long {
        val vm = Runtime.getRuntime()
        return vm.totalMemory() - vm.freeMemory()
    }

    private fun releasedTask(links: AsyncTaskLinks, queue: ReferenceQueue<Any>): WeakReference<Any> {
        val item = Any()
        links.enqueue(item, "weak", "released")
        return WeakReference(item, queue)
    }

    private fun measure(): JSONObject {
        val result = JSONObject().put("heap_start_bytes", heapBytes())
        val ttl = AsyncTaskLinks()
        var calls = 0
        val delayed = Runnable { calls++ }
        ttl.enqueue(delayed, "ttl", "delayed")
        val start = SystemClock.elapsedRealtime()

        val capacity = AsyncTaskLinks()
        val items = List(2049) { Any() }
        var last = JSONObject()
        items.forEachIndexed { i, task -> last = capacity.enqueue(task, "capacity", i.toString()) }
        result.put("submitted", items.size).put("evicted", last.getLong("evicted_total"))
            .put("oldest", capacity.execute(items.first(), "capacity"))
            .put("second_oldest", capacity.execute(items[1], "capacity"))
            .put("newest", capacity.execute(items.last(), "capacity"))
            .put("heap_after_capacity_bytes", heapBytes())

        val links = AsyncTaskLinks()
        val retained = Any()
        links.enqueue(retained, "weak", "retained")
        val queue = ReferenceQueue<Any>()
        val weak = releasedTask(links, queue)
        var collected = false
        var attempts = 0
        while (!collected && attempts < 10) {
            attempts++
            Runtime.getRuntime().gc()
            collected = queue.remove(300) === weak
        }
        result.put("weak_reference_enqueued", collected && weak.get() == null)
            .put("gc_requests", attempts).put("retained_control", links.execute(retained, "weak"))
        val original = Runnable { calls++ }
        val wrapper = Runnable { original.run() }
        links.enqueue(original, "wrapped", "original")
        result.put("wrapper", links.execute(wrapper, "wrapped"))
        wrapper.run()
        result.put("original", links.execute(original, "wrapped"))

        val remaining = 61000 - (SystemClock.elapsedRealtime() - start)
        if (remaining > 0) SystemClock.sleep(remaining)
        result.put("delay_ms", SystemClock.elapsedRealtime() - start)
            .put("expired", ttl.execute(delayed, "ttl"))
        delayed.run()
        return result.put("runnable_calls", calls).put("heap_end_bytes", heapBytes())
    }
}
