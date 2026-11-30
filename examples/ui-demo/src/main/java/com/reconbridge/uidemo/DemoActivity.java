package com.reconbridge.uidemo;

import android.app.Activity;
import android.os.Bundle;
import android.view.Gravity;
import android.widget.Button;
import android.widget.FrameLayout;

public class DemoActivity extends Activity {
    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        Button button = new Button(this);
        button.setText("Start");
        button.setAllCaps(false);
        button.setOnClickListener(view -> button.setText("Done"));
        FrameLayout page = new FrameLayout(this);
        page.addView(button, new FrameLayout.LayoutParams(-2, -2, Gravity.CENTER));
        setContentView(page);
    }
}
