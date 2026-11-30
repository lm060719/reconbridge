package com.reconbridge.uidemo;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.WindowManager;
import android.widget.EditText;
import android.widget.TextView;

public class FormActivity extends Activity {
    private static final String DETAILS = "details";
    private int clicks;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.form);
        TextView heading = findViewById(R.id.heading);
        TextView count = findViewById(R.id.count);
        EditText input = findViewById(R.id.input);
        input.setShowSoftInputOnFocus(false);
        boolean details = getIntent().getBooleanExtra(DETAILS, false);
        clicks = state == null ? getIntent().getIntExtra("clicks", 0) : state.getInt("clicks");
        count.setText("Clicks " + clicks);
        if (details) {
            heading.setText("Details");
            input.requestFocus();
            input.setSelection(input.length());
        }
        findViewById(R.id.advance).setOnClickListener(view -> {
            clicks++;
            count.setText("Clicks " + clicks);
            if (!details) {
                startActivity(new Intent(this, FormActivity.class)
                        .putExtra(DETAILS, true).putExtra("clicks", clicks));
            }
        });
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (event.getKeyCode() == KeyEvent.KEYCODE_ENTER && getIntent().getBooleanExtra(DETAILS, false)) {
            if (event.getAction() == KeyEvent.ACTION_UP) {
                ((TextView) findViewById(R.id.heading)).setText("Submitted");
            }
            return true;
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putInt("clicks", clicks);
    }
}
