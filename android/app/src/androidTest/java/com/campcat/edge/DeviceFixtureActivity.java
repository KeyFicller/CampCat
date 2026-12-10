package com.campcat.edge;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.FrameLayout;

public class DeviceFixtureActivity extends Activity {
    public static final int BEFORE = 0xff126dca;
    public static final int AFTER = 0xffe64315;
    public static final int BUTTON = 0xffdafe27;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout scene = new FrameLayout(this);
        scene.setContentDescription("CampCat device fixture");
        scene.setBackgroundColor(BEFORE);

        View button = new View(this);
        button.setContentDescription("Change fixture color");
        button.setBackgroundColor(BUTTON);
        button.setOnClickListener(view -> scene.setBackgroundColor(AFTER));
        FrameLayout.LayoutParams placement = new FrameLayout.LayoutParams(96, 96);
        placement.leftMargin = 130;
        placement.topMargin = 210;
        scene.addView(button, placement);
        setContentView(scene);
    }
}
