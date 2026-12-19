import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { render } from "../../test-utils";
import { NumberSetting } from "./SettingFields";

describe("NumberSetting", () => {
  it("puts the stored number back when a typed number is refused", () => {
    const onSave = vi.fn();
    render(<NumberSetting label="Results per search" hint="Pages." value={3} onSave={onSave} />);
    let box = screen.getByLabelText("Results per search") as HTMLInputElement;
    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: "0" } });
    fireEvent.blur(box);
    expect(onSave).not.toHaveBeenCalled();
    box = screen.getByLabelText("Results per search") as HTMLInputElement;
    expect(box.value).toBe("3");
  });

  it("puts the stored whole number back when a fraction is refused, and saves one that is accepted", () => {
    const onSave = vi.fn();
    render(<NumberSetting label="Pages" hint="Pages." value={3} onSave={onSave} />);
    let box = screen.getByLabelText("Pages") as HTMLInputElement;
    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: "2.5" } });
    fireEvent.blur(box);
    box = screen.getByLabelText("Pages") as HTMLInputElement;
    expect(box.value).toBe("3");
    fireEvent.focus(box);
    fireEvent.change(box, { target: { value: "5" } });
    fireEvent.blur(box);
    expect(onSave).toHaveBeenCalledWith(5);
  });
});
