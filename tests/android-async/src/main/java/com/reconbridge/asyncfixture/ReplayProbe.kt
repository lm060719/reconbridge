package com.reconbridge.asyncfixture

import android.app.Activity
import android.app.Application
import android.app.Instrumentation
import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import android.os.Process
import com.reconbridge.tracer.TraceCorrelation
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.Callable
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

private fun captureBatch(): JSONArray {
    val tracker = TraceCorrelation
    val events = JSONArray()
    val item = Any()
    val ready = CountDownLatch(1)
    val pool = Executors.newFixedThreadPool(2)

    fun record(correlation: JSONObject, phase: String) {
        val event = JSONObject().put("package", Application.getProcessName()).put("pid", Process.myPid())
            .put("process_instance", tracker.processInstance).put("phase", phase).put("tid", Process.myTid())
            .put("correlation", JSONObject(correlation.toString()))
        synchronized(events) { events.put(event) }
    }
    try {
        val tasks = listOf("first", "second").map { namespace ->
            val queue = ArrayBlockingQueue<Any>(1)
            val submission = tracker.begin()
            val span = submission.getString("span_id")
            val link = tracker.tasks.enqueue(item, namespace, span).put("role", "enqueue")
            submission.put("async", link)
            record(submission, "before")
            link.put("enqueue_returned_successfully", queue.offer(item))
            record(submission, "after")
            tracker.end(span)
            pool.submit(Callable {
                check(ready.await(10, TimeUnit.SECONDS))
                val execution = tracker.begin()
                try {
                    val task = queue.remove()
                    check(task === item)
                    execution.put("async", tracker.tasks.execute(task, namespace).put("role", "execute"))
                    record(execution, "before")
                    record(execution, "after")
                } finally {
                    tracker.end(execution.getString("span_id"))
                }
            })
        }
        ready.countDown()
        tasks.forEach { it.get(15, TimeUnit.SECONDS) }
        return events
    } finally {
        ready.countDown()
        pool.shutdownNow()
    }
}

class Worker : ContentProvider() {
    override fun onCreate() = true
    override fun call(method: String, arg: String?, extras: Bundle?): Bundle {
        require(method == "capture")
        return Bundle().apply { putString("events", captureBatch().toString()) }
    }
    override fun query(uri: Uri, p: Array<out String>?, s: String?, a: Array<out String>?, o: String?): Cursor? = null
    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, s: String?, a: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, s: String?, a: Array<out String>?) = 0
}

class ReplayProbe : Instrumentation() {
    override fun onCreate(arguments: Bundle?) { super.onCreate(arguments); start() }
    override fun onStart() {
        val output = Bundle()
        try {
            val main = captureBatch()
            val uri = Uri.parse("content://com.reconbridge.asyncfixture.worker")
            val worker = targetContext.contentResolver.call(uri, "capture", null, null)
            val child = JSONArray(requireNotNull(worker?.getString("events")))
            for (i in 0 until child.length()) main.put(child.getJSONObject(i))
            output.putString("events", main.toString())
            finish(Activity.RESULT_OK, output)
        } catch (e: Exception) {
            output.putString("error", e.toString())
            finish(Activity.RESULT_CANCELED, output)
        }
    }
}
