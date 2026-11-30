# This file is part of rinohtype, the Python document preparation system.
#
# Copyright (c) Brecht Machiels.
#
# Use of this source code is subject to the terms of the GNU Affero General
# Public License v3. See the LICENSE file or http://www.gnu.org/licenses/.

"""
Base classes for flowable and floating document elements. These are elements
that make up the content of a document and are rendered onto its pages.

* :class:`Flowable`: Element that is rendered onto a :class:`Container`.
* :class:`FlowableStyle`: Style class specifying the vertical space surrounding
                          a :class:`Flowable`.
* :class:`Floating`: Decorator to transform a :class:`Flowable` into a floating
                     element.
"""


from copy import copy
from itertools import chain
from token import NAME

from .attribute import (AcceptNoneAttributeType, Attribute, OptionSet, Bool,
                        OverrideDefault)
from .color import Color
from .dimension import Dimension, PT, DimensionBase
from .draw import ShapeStyle, Rectangle, Line, LineStyle, Stroke
from .layout import (InlineDownExpandingContainer, VirtualContainer,
                     MaybeContainer, ContainerOverflow, EndOfContainer,
                     PageBreakException, ReflowRequired)
from .style import Styled, Style
from .text import StyledText
from .util import clamp, ReadAliasAttribute


__all__ = ['Flowable', 'FlowableStyle',
           'FlowableWidth', 'HorizontalAlignment', 'Break',
           'DummyFlowable', 'AnchorFlowable', 'WarnFlowable',
           'SetMetadataFlowable', 'SetUserStringFlowable',
           'SetOutOfLineFlowables',
           'GroupedFlowables', 'StaticGroupedFlowables',
           'LabeledFlowable', 'GroupedLabeledFlowables',
           'Float', 'PageBreak']


class FlowableWidth(OptionSet):
    """Controls the width of a flowable"""

    values = ('auto', 'fill')

    @classmethod
    def check_type(cls, value):
        return Dimension.check_type(value) or super().check_type(value)

    @classmethod
    def from_tokens(cls, tokens, source):
        if tokens.next.type == NAME:
            return super().from_tokens(tokens, source)
        else:
            return Dimension.from_tokens(tokens, source)

    @classmethod
    def doc_format(cls):
        return super(cls, cls).doc_format() + ' or ' + Dimension.doc_format()


class HorizontalAlignment(OptionSet):
    """Controls horizontal placement"""

    values = 'left', 'right', 'center'


class Break(OptionSet):
    values = (None, 'any', 'left', 'right',
              'any restart', 'left restart', 'right restart')


class FlowableStyle(Style):
    width = Attribute(FlowableWidth, 'auto', 'Width to render the flowable at')
    horizontal_align = Attribute(HorizontalAlignment, 'left',
                                 'Horizontal alignment of the flowable')
    space_above = Attribute(Dimension, 0, 'Vertical space preceding the '
                                          'flowable')
    space_below = Attribute(Dimension, 0, 'Vertical space following the '
                                          'flowable')
    margin_left = Attribute(Dimension, 0, 'Left margin')
    margin_right = Attribute(Dimension, 0, 'Right margin')
    padding = Attribute(Dimension, 0, 'Padding')
    padding_left = Attribute(Dimension, 0, 'Left padding')
    padding_right = Attribute(Dimension, 0, 'Right padding')
    padding_top = Attribute(Dimension, 0, 'Top padding')
    padding_bottom = Attribute(Dimension, 0, 'Bottom padding')
    keep_with_next = Attribute(Bool, False, 'Keep this flowable and the next '
                                            'on the same page')
    border = Attribute(Stroke, None, 'Border surrounding the flowable')
    border_left = Attribute(Stroke, None, 'Border left of the flowable')
    border_right = Attribute(Stroke, None, 'Border right of the flowable')
    border_top = Attribute(Stroke, None, 'Border above the flowable')
    border_bottom = Attribute(Stroke, None, 'Border below the flowable')
    background_color = Attribute(Color, None, "Color of the area within the "
                                              "flowable's borders")
    page_break = Attribute(Break, None, 'Type of page break to insert '
                                        'before rendering this flowable')


class FlowableState(object):
    """Stores a flowable's rendering state, which can be copied.

    This enables saving the rendering state at certain points in the rendering
    process, so rendering can later be resumed at those points, if needed.

    """

    def __init__(self, flowable, _initial=True):
        self.flowable = flowable
        self.initial = _initial

    def __copy__(self):
        return self.__class__(self.flowable, _initial=self.initial)

    completed = False


class CompletedFlowableState(FlowableState):

    def __init__(self):
        super().__init__(None, _initial=False)

    def __copy__(self):
        return self.__class__()

    completed = True


class Flowable(Styled):
    """A document element that can be "flowed" into a container on the page.

    A flowable can adapt to the width of the container, or it can horizontally
    align itself in the container.

    Args:
      align (HorizontalAlignment): horizontal alignment of the flowable
      width (FlowableWidth or DimensionBase): the width of the flowable.

    """

    style_class = FlowableStyle
    break_exception = PageBreakException

    def __init__(self, align=None, width=None,
                 id=None, style=None, parent=None, source=None):
        """Initialize this flowable and associate it with the given `style` and
        `parent` (see :class:`Styled`)."""
        super().__init__(id=id, style=style, parent=parent, source=source)
        self.align = align
        self.width = width

    @property
    def level(self):
        try:
            return self.parent.level
        except AttributeError:
            return 0

    @property
    def section(self):
        try:
            return self.parent.section
        except AttributeError:
            return None

    def is_hidden(self, container):
        return self.get_style('hide', container)

    def initial_state(self, container):
        return FlowableState(self)

    def mark_page_nonempty(self, container):
        if not self.get_style('keep_with_next', container):
            container.mark_page_nonempty()

    def _width(self, container):
        return self.width or self.get_style('width', container)

    def _align(self, container, bordered_width):
        align = self.align or self.get_style('horizontal_align', container)
        if align == HorizontalAlignment.LEFT:
            return
        if self._width(container) == FlowableWidth.FILL:
            self.warn("horizontal_align has no effect on flowables for which "
                      "width is set to 'fill'", container)
            return
        if align == HorizontalAlignment.CENTER:
            offset = float(container.width - bordered_width) / 2
        elif align == HorizontalAlignment.RIGHT:
            offset = float(container.width - bordered_width)
        container.left += offset

    def page_break(self, container, state):
        page_break = self.get_style('page_break', container)
        break_type = page_break.split()[0] if page_break else None
        if page_break:
            context = container.context
            page = context.page
            page_number = page.number
            next_page_type = 'right' if page_number % 2 == 0 else 'left'
            if not page._empty or break_type == next_page_type:
                if break_type == Break.ANY:
                    page_break = page_break.replace('any', next_page_type)
                chain = context.top_level_container.chain
                raise self.break_exception(page_break, chain, state)

    def flow(self, container, last_descender, state=None, space_below=0,
             **kwargs):
        """Flow this flowable into `container` and return the vertical space
        consumed.

        The flowable's contents are preceded by a vertical space with a height
        as specified in its style's `space_above` attribute. Similarly, the
        flowed content is followed by a vertical space with a height given
        by the `space_below` style attribute."""
        top_to_baseline = 0
        state = state or self.initial_state(container)
        if state.initial:
            self.page_break(container, state)
            space_above = self.get_style('space_above', container)
            if not container.advance2(float(space_above)):
                raise EndOfContainer(state)
            top_to_baseline += float(space_above)
        self_space_below = float(self.get_style('space_below', container))
        margin_left = float(self.get_style('margin_left', container))
        margin_right = float(self.get_style('margin_right', container))
        reference_id = self.get_id(container.document, create=False)
        right = float(container.width) - margin_right
        container.register_styled(self, continued=not state.initial)
        margin_container = InlineDownExpandingContainer('MARGIN', container,
                                                        left=margin_left,
                                                        right=right)
        initial_before = state.initial
        state, width, inner_top_to_baseline, descender = \
            self.flow_inner(margin_container, last_descender, state=state,
                            space_below=space_below + self_space_below,
                            **kwargs)
        self._align(margin_container, width)
        initial_after = state is not None and state.initial
        top_to_baseline += inner_top_to_baseline

        annotation = self.get_annotation(container)
        if annotation:
            height = float(margin_container.height)
            margin_container.canvas.annotate(annotation, 0, 0, width, height)
        self.mark_page_nonempty(container)
        if initial_before and not initial_after:
            if reference_id:
                self.create_destination(margin_container, True)

        if state is not None:
            raise EndOfContainer(state)

        container.advance2(self_space_below, ignore_overflow=True)
        container.document.progress(self, container)
        return margin_left + width + margin_right, top_to_baseline, descender

    def _border_width(self, attribute, container):
        border = self.get_style(attribute, container)
        return border.width if border else 0

    def _horizontal_padding_and_borders(self, container):
        """Return the left and right padding and border widths (floats)"""
        padding = self.get_style('padding', container)
        padding_left = self.get_style('padding_left', container) or padding
        padding_right = self.get_style('padding_right', container) or padding
        border = self._border_width('border', container)
        border_left = self._border_width('border_left', container) or border
        border_right = self._border_width('border_right', container) or border
        return (float(padding_left), float(padding_right), float(border_left),
                float(border_right))

    def flow_width(self, container):
        """Return the width this flowable takes up when flowed into `container`

        This is the width returned by :meth:`flow`. It is determined from the
        flowable's content where possible (see :meth:`content_width`), and
        otherwise by flowing the flowable into `container`, which must be a
        container that is never placed.

        """
        cls = type(self)
        if cls.flow is Flowable.flow and cls.flow_inner is Flowable.flow_inner:
            margin_left = float(self.get_style('margin_left', container))
            margin_right = float(self.get_style('margin_right', container))
            padding_left, padding_right, border_left, border_right = \
                self._horizontal_padding_and_borders(container)
            # the same expressions as for the containers created by flow()
            margin_width = float(container.width) - margin_right - margin_left
            padding_width = ((margin_width - padding_right - border_right)
                             - (padding_left + border_left))
            content_width = self.content_width(padding_width, container)
            if content_width is not None:
                padding_h = padding_left + padding_right
                border_h = border_left + border_right
                bordered_width = content_width + padding_h + border_h
                return margin_left + bordered_width + margin_right
        width, _, _ = self.flow(container, None)
        return width

    def content_width(self, width, container):
        """Return the width of this flowable's content, as returned by
        :meth:`render`, when rendered into a container of `width`

        Returns `None` if this can only be determined by rendering.
        `container` is only used for looking up styles and the like.

        """
        return None

    def flow_inner(self, container, last_descender, state=None, space_below=0,
                   **kwargs):
        draw_top = state.initial
        width = self._width(container)
        padding = self.get_style('padding', container)
        padding_top = float(self.get_style('padding_top', container)
                            or padding)
        padding_bottom = float(self.get_style('padding_bottom', container)
                               or padding)
        padding_left, padding_right, border_left, border_right = \
            self._horizontal_padding_and_borders(container)
        padding_h = padding_left + padding_right
        border = self._border_width('border', container)
        border_top = self._border_width('border_top', container) or border
        border_bottom = (self._border_width('border_bottom', container)
                         or border)
        border_h = border_left + border_right
        left = padding_left + border_left
        right = container.width - padding_right - border_right
        padding_border_bottom = padding_bottom + float(border_bottom)
        total_space_below = space_below + padding_border_bottom
        last_descender = None if border_top else last_descender
        if draw_top:
            if not container.advance2(float(border_top) + padding_top):
                return state, 0, 0, last_descender
        pad_cntnr = InlineDownExpandingContainer('PADDING', container,
                                                 left=left, right=right)
        try:
            content_width, first_line_ascender, descender = \
                self.render(pad_cntnr, last_descender, state=state,
                            space_below=total_space_below, **kwargs)
            state = None
            assert container.advance2(padding_border_bottom)
        except EndOfContainer as eoc:
            state = eoc.flowable_state
            first_line_ascender = 0
            descender = last_descender
            try:
                content_width = state.width
            except AttributeError:
                content_width = pad_cntnr.width
        padded_width = content_width + padding_h
        bordered_width = padded_width + border_h
        if isinstance(width, DimensionBase) or width == FlowableWidth.AUTO:
            frame_width = bordered_width
        else:
            assert width == FlowableWidth.FILL
            frame_width = container.width
        if state is None or not state.initial:
            self.render_frame(container, frame_width, container.height,
                              top=draw_top, bottom=state is None)
        top_to_baseline = (float(border_top) + padding_top
                           + first_line_ascender)
        descender = None if border_bottom else descender
        return state, bordered_width, top_to_baseline, descender

    def render_frame(self, container, width, height, top=True, bottom=True):
        if container.never_placed:      # only measuring; no need to draw
            return
        width, height = float(width), - float(height)
        border = self.get_style('border', container)
        border_left = self.get_style('border_left', container) or border
        border_right = self.get_style('border_right', container) or border
        border_top = self.get_style('border_top', container) or border
        border_bottom = self.get_style('border_bottom', container) or border
        background_color = self.get_style('background_color', container)
        if background_color:
            fill_style = ShapeStyle(stroke=None, fill_color=background_color)
            rect = Rectangle((0, 0), width, height, style=fill_style,
                             parent=self)
            rect.render(container)

        def offset_border(coord, stroke, corr_x, corr_y):
            return (coord + corr * float(stroke.width) / 2
                    for (coord, corr) in zip(coord, (corr_x, corr_y)))

        def render_border(start, end, stroke, corr_x, corr_y):
            if stroke is None:
                return
            Line(offset_border(start, stroke, corr_x, corr_y),
                 offset_border(end, stroke, corr_x, corr_y),
                 style=LineStyle(stroke=stroke)).render(container)

        if top:
            render_border((0, 0), (width, 0), border_top, 0, -1)
        render_border((0, 0), (0, height), border_left, 1, 0)
        render_border((width, 0), (width, height), border_right, -1, 0)
        if bottom:
            render_border((0, height), (width, height), border_bottom, 0, 1)

    def render(self, container, descender, state, space_below=0, **kwargs):
        """Renders the flowable's content to `container`, with the flowable's
        top edge lining up with the container's cursor. `descender` is the
        descender height of the preceding line or `None`."""
        raise NotImplementedError


# flowables that do not render anything (but with optional side-effects)

class DummyFlowable(Flowable):
    """A flowable that does not directly place anything on the page.

    Subclasses can produce side-effects to affect the output in another way.

    """

    style_class = None

    def __init__(self, id=None, parent=None, source=None):
        super().__init__(id=id, parent=parent, source=source)

    def get_style(self, attribute, flowable_target):
        return dict(keep_with_next=True,
                    hide=False)[attribute]

    def flow(self, container, last_descender, state=None, space_below=0,
             **kwargs):
        return 0, 0, last_descender


class AnchorFlowable(DummyFlowable):
    """A dummy flowable that registers a destination anchor.

    Places a destination for the flowable's ID at the current cursor position.

    """

    def flow(self, container, last_descender, state=None, **kwargs):
        self.create_destination(container, True)
        return super().flow(container, last_descender, state=state, **kwargs)


class WarnFlowable(DummyFlowable):
    """A dummy flowable that emits a warning during the rendering stage.

    Args:
        message (str): the warning message to emit

    """

    def __init__(self, message, parent=None, source=None):
        super().__init__(parent=parent, source=source)
        self.message = message

    def flow(self, container, last_descender, state=None, **kwargs):
        self.warn(self.message, container)
        return super().flow(container, last_descender, state)


class SetMetadataFlowable(DummyFlowable):
    """A dummy flowable that stores metadata in the document.

    The metadata is passed as keyword arguments. It will be available to other
    flowables during the rendering stage.

    """

    def __init__(self, parent=None, **metadata):
        super().__init__(parent=parent)
        self.metadata = metadata

    def build_document(self, flowable_target):
        flowable_target.document.metadata.update(self.metadata)


class SetUserStringFlowable(DummyFlowable):
    """Add an entry to the document's :class:`UserStrings`"""
    def __init__(self, label, content, parent=None):
        super().__init__(parent=parent)
        self.label = label
        self.content = content

    def build_document(self, flowable_target):
        doc = flowable_target.document
        doc.set_string(self.label, self.content, user=True)


class SetOutOfLineFlowables(DummyFlowable):
    def __init__(self, names, flowables, parent=None):
        super().__init__(parent=parent)
        self.names = names
        self.flowables = flowables

    def build_document(self, flowable_target):
        for name in self.names:
            flowable_target.document.supporting_matter[name].extend(self.flowables)


# grouping flowables

class GroupedFlowablesState(FlowableState):
    def __init__(self, groupedflowables, flowables, first_flowable_state=None,
                 _initial=True, _index=0):
        super().__init__(groupedflowables, _initial)
        # the list of flowables is not modified, so copies share it
        self.flowables = (flowables if isinstance(flowables, list)
                          else list(flowables))
        self.first_flowable_state = first_flowable_state
        self._index = _index

    groupedflowables = ReadAliasAttribute('flowable')

    @property
    def at_end(self):
        return self._index >= len(self.flowables)

    @property
    def content_flowable_state(self):
        return self

    def __copy__(self):
        copy_first_flowable_state = copy(self.first_flowable_state)
        return self.__class__(self.groupedflowables, self.flowables,
                              copy_first_flowable_state, _initial=self.initial,
                              _index=self._index)

    def next_flowable(self):
        try:
            result = self.flowables[self._index], self.first_flowable_state
        except IndexError:
            raise StopIteration
        self._index += 1
        self.first_flowable_state = None
        return result

    def prepend(self, first_flowable_state):
        self._index -= 1
        if first_flowable_state:
            self.first_flowable_state = first_flowable_state
            self.initial = self.initial and first_flowable_state.initial


class GroupedFlowablesStyle(FlowableStyle):
    width = OverrideDefault('fill')

    title = Attribute(StyledText, None, 'Title to precede the flowables')
    flowable_spacing = Attribute(Dimension, 0, 'Spacing between flowables')
    same_page = Attribute(Bool, False, "Keep all flowables on a single page,"
                                       " if possible.")


class GroupedFlowables(Flowable):
    """Groups a list of flowables and renders them one below the other.

    Makes sure that a flowable for which `keep_with_next` is enabled is not
    seperated from the flowable that follows it.

    Subclasses should implement :meth:`flowables`.

    """

    style_class = GroupedFlowablesStyle

    def flowables(self, container):
        """Generator yielding the :class:`Flowable`\\ s to group"""
        raise NotImplementedError

    def initial_state(self, container):
        flowables_iter = self.flowables(container)
        title_text = self.get_style('title', container)
        if title_text:
            from .paragraph import Paragraph
            title = Paragraph(title_text.copy(), style='title')
            flowables_iter = chain((title, ), flowables_iter)
        return GroupedFlowablesState(self, flowables_iter)

    def mark_page_nonempty(self, container):
        pass   # only the children place content on the page

    def content_width(self, width, container):
        if type(self).render is not GroupedFlowables.render:
            return None
        inner = VirtualContainer(container, width=width, never_placed=True)
        max_flowable_width = 0
        for flowable in self.initial_state(inner).flowables:
            if flowable.is_hidden(inner):
                continue
            flowable.parent = self
            max_flowable_width = max(max_flowable_width,
                                     flowable.flow_width(inner))
        return max_flowable_width

    def render(self, container, descender, state, first_line_only=False,
               **kwargs):
        max_flowable_width = 0
        first_top_to_baseline = None
        item_spacing = self.get_style('flowable_spacing', container)
        same_page = self.get_style('same_page', container)
        empty_page = container.page._empty
        initial_state = copy(state)
        saved_state = copy(state)
        try:
            while True:
                width, top_to_baseline, descender = \
                    self._flow_with_next(state, container, descender,
                                         first_line_only=first_line_only,
                                         **kwargs)
                if first_top_to_baseline is None:
                    first_top_to_baseline = top_to_baseline
                max_flowable_width = max(max_flowable_width, width)
                if first_line_only:
                    break
                saved_state = copy(state)
                container.advance2(item_spacing, ignore_overflow=True)
        except LastFlowableException as exc:
            descender = exc.last_descender
            if container.top_level_container.cursor:  # if something was rendered
                super().mark_page_nonempty(container)
        except KeepWithNextException:
            raise EndOfContainer(saved_state)
        except (EndOfContainer, PageBreakException) as exc:
            if same_page and not empty_page:
                raise EndOfContainer(initial_state)
            state.prepend(exc.flowable_state)
            exc.flowable_state = state
            raise exc
        return max_flowable_width, first_top_to_baseline or 0, descender

    def _flow_with_next(self, state, container, descender, space_below=0,
                        **kwargs):
        try:
            flowable, flowable_state = state.next_flowable()
            while flowable.is_hidden(container):
                flowable, flowable_state = state.next_flowable()
            if flowable_state and flowable_state.completed:
                flowable, flowable_state = state.next_flowable()
        except StopIteration:
            raise LastFlowableException(descender)
        flowable.parent = self
        with MaybeContainer(container) as maybe_container:
            max_flowable_width, top_to_baseline, descender = \
                flowable.flow(maybe_container, descender, state=flowable_state,
                              space_below=space_below if state.at_end else 0,
                              **kwargs)
        state.initial = False
        state.first_flowable_state = None
        if flowable.get_style('keep_with_next', container):
            item_spacing = self.get_style('flowable_spacing', container)
            maybe_container.advance(item_spacing)
            try:
                width, _, descender = self._flow_with_next(state, container,
                                                           descender,
                                                           space_below=space_below,
                                                           **kwargs)
            except EndOfContainer as eoc:
                if eoc.flowable_state.initial:
                    maybe_container.do_place(False)
                    raise KeepWithNextException
                else:
                    raise eoc
            max_flowable_width = max(max_flowable_width, width)
        return max_flowable_width, top_to_baseline, descender


class KeepWithNextException(Exception):
    pass


class LastFlowableException(Exception):
    def __init__(self, last_descender):
        self.last_descender = last_descender


class StaticGroupedFlowables(GroupedFlowables):
    """Groups a static list of flowables.

    Args:
        flowables (iterable[Flowable]): the flowables to group

    """

    def __init__(self, flowables, align=None, width=None,
                 id=None, style=None, parent=None, source=None):
        super().__init__(align=align, width=width,
                         id=id, style=style, parent=parent, source=source)
        self.children = []
        for flowable in flowables:
            self.append(flowable)

    @property
    def elements(self):
        for child in self.children:
            for element in child.elements:
                yield element

    def append(self, flowable):
        flowable.parent = self
        self.children.append(flowable)

    def flowables(self, container):
        return iter(self.children)

    def build_document(self, flowable_target):
        super().build_document(flowable_target)
        for flowable in self.flowables(flowable_target):
            flowable.build_document(flowable_target)

    def prepare(self, flowable_target):
        super().prepare(flowable_target)
        for flowable in self.flowables(flowable_target):
            flowable.parent = self
            flowable.prepare(flowable_target)

    @property
    def empty(self):
        return not self.children


class FlowablesList(AcceptNoneAttributeType):
    @classmethod
    def check_type(cls, value):
        if not (super().check_type(value) or isinstance(value, (list, tuple))):
            return False
        return value is None or all(isinstance(val, Flowable) for val in value)

    @classmethod
    def parse_string(cls, string, source):
        from . import styleds, reference

        locals = {}
        locals.update(reference.__dict__)
        locals.update(styleds.__dict__)
        flowables = eval(string, {'__builtins__':{}}, locals)    # TODO: parse!
        return [StaticGroupedFlowables(flowables, source=source)]

    @classmethod
    def doc_format(cls):
        return ('Python source code that represents a list of '
                ':class:`.Flowable`\\ s')


class LabelPosition(OptionSet):
    values = ('left', 'right')


class LabeledFlowableStyle(FlowableStyle):
    label = Attribute(FlowablesList, None, 'Custom label to override the default')
    label_position = Attribute(LabelPosition, 'left', 'Where to place the label')
    label_min_width = Attribute(Dimension, 12*PT, 'Minimum label width')
    label_max_width = Attribute(Dimension, 80*PT, 'Maximum label width')
    label_spacing = Attribute(Dimension, 3*PT, 'Spacing between a label and '
                                               'the labeled flowable')
    align_baselines = Attribute(Bool, True, 'Line up the baselines of the '
                                            'label and the labeled flowable')
    wrap_label = Attribute(Bool, False, 'Wrap the label at `label_max_width`')


class LabeledFlowableState(FlowableState):
    def __init__(self, flowable, content_flowable_state, _initial=True):
        super().__init__(flowable, _initial=_initial)
        self.content_flowable_state = content_flowable_state

    def update(self, content_flowable_state=None):
        if content_flowable_state:
            self.content_flowable_state = content_flowable_state
        self.initial = self.initial and self.content_flowable_state.initial

    def __copy__(self):
        return self.__class__(self.flowable, copy(self.content_flowable_state),
                              _initial=self.initial)


class LabeledFlowable(Flowable):
    """A flowable with a label.

    The flowable and the label are rendered side-by-side. If the label exceeds
    the `label_max_width` style attribute value, the flowable is rendered below
    the label.

    Args:
        label (Flowable): the label for the flowable
        flowable (Flowable): the flowable to label

    """

    style_class = LabeledFlowableStyle

    def __init__(self, label, flowable, id=None, style=None, parent=None):
        super().__init__(id=id, style=style, parent=parent)
        self._label = label     # parent is set in prepare()
        self.flowable = flowable
        flowable.parent = self

    def prepare(self, flowable_target):
        super().prepare(flowable_target)
        custom_label = self.get_style('label', flowable_target)
        if custom_label:
            self.label = StaticGroupedFlowables(copy(custom_label),
                                                style='label')
        else:
            self.label = self._label
        self.label.parent = self
        self.label.prepare(flowable_target)
        self.flowable.prepare(flowable_target)

    def label_width(self, container):
        label_min_width = self.get_style('label_min_width', container)
        label_max_width = self.get_style('label_max_width', container)
        virtual_container = VirtualContainer(container, never_placed=True)
        label_width = self.label.flow_width(virtual_container)
        spillover = (label_width > label_max_width.to_points(container.width)
                     if label_max_width else True)
        return max(label_width, label_min_width), spillover

    def initial_state(self, container):
        initial_content_state = self.flowable.initial_state(container)
        return LabeledFlowableState(self, initial_content_state)

    def render(self, container, last_descender, state, label_column_width=None,
               space_below=0, **kwargs):
        def style(name):
            return self.get_style(name, container)

        label_min_width = style('label_min_width').to_points(container.width)
        label_max_width_ = style('label_max_width')
        label_max_width = (label_max_width_.to_points(container.width)
                           if label_max_width_ else float('+inf'))
        align_baselines = style('align_baselines')

        free_label_width, _ = self.label_width(container)
        label_spillover = False
        label_width = label_column_width or clamp(label_min_width,
                                                  free_label_width,
                                                  label_max_width)
        if label_max_width is None:
            label_spillover = True
        elif free_label_width > label_width:
            if style('wrap_label'):
                vcontainer = VirtualContainer(container, width=label_max_width,
                                              never_placed=True)
                wrapped_width = self.label.flow_width(vcontainer)
                if wrapped_width < label_max_width:
                    label_width = wrapped_width
                else:
                    label_width = label_min_width
                    label_spillover = True
            else:
                label_spillover = True

        label_position = style('label_position')
        if label_position == 'left':
            label_left = 0
            content_left = label_width + style('label_spacing')
            content_width = None
        else:
            label_left = container.width - label_width - style('label_spacing')
            content_left = 0
            content_width = label_left
        max_label_width = None if label_spillover else label_width

        if align_baselines and (state.initial and not label_spillover):
            label_baseline = find_baseline(self.label, container,
                                           last_descender,
                                           width=max_label_width)
            content_state_copy = copy(state.content_flowable_state)
            content_baseline = find_baseline(self.flowable, container,
                                             last_descender, left=content_left,
                                             state=content_state_copy)
        else:
            label_baseline = content_baseline = 0
        top_to_baseline = max(label_baseline, content_baseline)
        offset_label = top_to_baseline - label_baseline
        offset_content = top_to_baseline - content_baseline
        rendering_content = False
        try:
            with MaybeContainer(container) as maybe_container:
                if state.initial:
                    label_height, label_descender = \
                        self._flow_label(maybe_container, last_descender,
                                         max_label_width, label_left,
                                         offset_label, space_below)
                    if label_spillover:
                        maybe_container.advance(label_height)
                        last_descender = label_descender
                else:   # label was placed on previous page
                    label_height = label_descender = 0
                maybe_container.advance(offset_content)
                rendering_content = True
                content_height, content_descender, width = \
                    self._flow_content(maybe_container, last_descender, state,
                                       content_left, content_width, space_below)
        except (ContainerOverflow, EndOfContainer) as eoc:
            content_state = eoc.flowable_state if rendering_content else None
            state.update(content_state)
            raise EndOfContainer(state)
        if label_spillover or content_height > label_height:
            container.advance(content_height)
            descender = content_descender
        else:
            container.advance(label_height - offset_content)
            descender = label_descender
        return content_left + width, label_baseline, descender

    def _flow_label(self, container, last_descender, max_width, left, y_offset,
                    space_below):
        label_container = \
            InlineDownExpandingContainer('LABEL', container, left=left,
                                         width=max_width, advance_parent=False)
        label_container.advance(y_offset)
        _, _, label_descender = \
            self.label.flow(label_container, last_descender, None, space_below)
        return label_container.height, label_descender

    def _flow_content(self, container, last_descender, state, left, width,
                      space_below):
        content_container = \
            InlineDownExpandingContainer('CONTENT', container, left=left,
                                         width=width, advance_parent=False)
        width, _, content_descender \
            = self.flowable.flow(content_container, last_descender,
                                 state=state.content_flowable_state,
                                 space_below=space_below)
        return content_container.cursor, content_descender, width


def find_baseline(flowable, container, last_descender, state=None, **kwargs):
    virtual_container = VirtualContainer(container, never_placed=True)
    inline_ctnr = InlineDownExpandingContainer('DUMMY', virtual_container,
                                               advance_parent=False)
    _, baseline, _ = flowable.flow(inline_ctnr, last_descender,
                                   state=state, first_line_only=True)
    return baseline


class GroupedLabeledFlowables(GroupedFlowables):
    """Groups a list of labeled flowables, lining them up.



    """

    def _calculate_label_width(self, container):
        max_width = 0
        for flowable in self.flowables(container):
            width, splillover = flowable.label_width(container)
            if not splillover:
                max_width = max(max_width, width)
        return max_width

    def render(self, container, descender, state, **kwargs):
        if state.initial:
            max_label_width = self._calculate_label_width(container)
        else:
            max_label_width = state.max_label_width
        try:
            return super().render(container, descender, state=state,
                                  label_column_width=max_label_width, **kwargs)
        except EndOfContainer as eoc:
            eoc.flowable_state.max_label_width = max_label_width
            raise


class FloatLocation(OptionSet):

    values = (None, 'here', 'sideways')


class FloatStyle(FlowableStyle):
    float = Attribute(FloatLocation, None, 'Float the flowable to the top or '
                                           'bottom of the current page, to a '
                                           'dedicated page, or sideways to a '
                                           'dedicated page')


class Float(Flowable):
    """A flowable that can optionally be placed elsewhere on the page.

    If this flowable's `float` style attribute is set to ``True``, it is not
    flowed in line with the surrounding flowables, but it is instead flowed
    into another container pointed to by the former's
    :attr:`Container.float_space` attribute.

    This is typically used to place figures and tables at the top or bottom of
    a page, instead of in between paragraphs.

    """

    style_class = FloatStyle

    def flow(self, container, last_descender, state=None, **kwargs):
        document = container.document
        id = self.get_id(document)
        float = self.get_style('float', container)
        if float == FloatLocation.SIDEWAYS:
            if id not in document.registered_sideways_floats:
                document.add_sideways_float(self)
                state = CompletedFlowableState()
                self.page_break(container, state)
                return 0, 0, last_descender
        elif (float == FloatLocation.HERE and id not in document.floats):
            super().flow(container.float_space, None)
            document.floats.add(id)
            if not container.page.check_overflow():
                raise ReflowRequired
            return 0, 0, last_descender
        return super().flow(container, last_descender, state=state, **kwargs)


class PageBreak(Flowable):
    def __init__(self, page_break=Break.ANY):
        style = FlowableStyle(page_break=page_break)
        super().__init__(style=style)

    def render(self, container, last_descender, state=None, **kwargs):
        return 0, 0, last_descender
